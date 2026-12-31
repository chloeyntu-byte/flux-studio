"""Symmetric octagonal transformer geometry, in micrometres.

No third-party geometry package is required.  This is a generator-level
screen, not a replacement for the foundry DRC/LVS/RF signoff flow.
"""
from __future__ import division

import copy
import math
from collections import deque
from decimal import Decimal
from fractions import Fraction
from technology import spacing_for, drawing_grid, missing_rule_warnings


DEFAULT_PARAMETERS = {
    "inner_diameter": 110.0,
    "inner_width": 10.0,
    "outer_width": 10.0,
    "gap": 8.0,
    "leg_length": 45.0,
    "center_leg_gap": 30.0,
    "pair_leg_gap": 15.0,
    "pgs_extent": 95.0,
    "pgs_width": 0.4,
    "pgs_spine_width": None,
    "pgs_spacing": 4.0,
    "pgs_shape": "octagon",
    "ring_gap": 20.0,
    "ring_width": 5.0,
}
DEFAULT_PARAMETERS.update({"pgs_enabled": True, "ring_enabled": True, "ring_extent": 103.0, "ring_shape": "square", "pgs_connect_ring": False, "ground_route_width": 1.0})

# Native OA readback expands every cut into actual shapes.  Reject excessive
# arrays rather than under-filling a legal metal overlap to hide the cost.
MAX_CUTS_PER_ARRAY = 10000
GRID_TOLERANCE = 1e-6  # fraction of one grid step treated as float noise
MAX_TOTAL_CUTS = 50000

PARAMETER_SCHEMA = [
    {"name": "inner_diameter", "label": "Inner opening diameter", "part": "body", "default": 110, "min": 30, "max": 1000, "step": 0.1, "unit": "um"},
    {"name": "inner_width", "label": "Inner winding width", "part": "body", "default": 10, "min": 0.1, "max": 100, "step": 0.1, "unit": "um"},
    {"name": "outer_width", "label": "Outer winding width", "part": "body", "default": 10, "min": 0.1, "max": 100, "step": 0.1, "unit": "um"},
    {"name": "gap", "label": "Winding edge spacing", "part": "body", "default": 8, "min": 0.1, "max": 100, "step": 0.1, "unit": "um"},
    {"name": "leg_length", "label": "Terminal extension below baseline", "part": "legs", "default": 45, "min": 5, "max": 500, "step": 0.1, "unit": "um"},
    {"name": "center_leg_gap", "label": "Inner terminal edge spacing", "part": "legs", "default": 30, "min": 0.1, "max": 200, "step": 0.1, "unit": "um"},
    {"name": "pair_leg_gap", "label": "Same-side terminal edge spacing", "part": "legs", "default": 15, "min": 0.1, "max": 200, "step": 0.1, "unit": "um"},
    {"name": "pgs_enabled", "label": "Include PGS", "part": "pgs", "default": True, "type": "boolean", "import_default": True},
    {"name": "ring_enabled", "label": "Include GND ring", "part": "ring", "default": True, "type": "boolean", "import_default": True},
    {"name": "pgs_extent", "label": "PGS physical extent", "part": "pgs", "default": None, "optional": True, "auto": {"measure": "winding_extent", "margin": 10}, "import_default": 95, "min": 5, "max": 1000, "step": 0.1, "unit": "um"},
    {"name": "pgs_width", "label": "PGS arm width", "part": "pgs", "default": 0.4, "min": 0.1, "max": 2, "step": 0.1, "unit": "um"},
    {"name": "pgs_spine_width", "label": "PGS spine width (blank follows arm width)", "part": "pgs", "default": None, "optional": True, "min": 0.1, "max": 2, "step": 0.1, "unit": "um"},
    {"name": "pgs_spacing", "label": "PGS arm edge spacing", "part": "pgs", "default": 4, "min": 0.1, "max": 100, "step": 0.1, "unit": "um"},
    {"name": "pgs_shape", "label": "PGS outline", "part": "pgs", "default": "octagon", "options": ["octagon", "square", "circle"]},
    {"name": "ring_extent", "label": "Ring inner extent", "part": "ring", "default": None, "optional": True, "auto": {"measure": "winding_extent", "margin": 30}, "import_default": 103, "min": 5, "max": 2000, "step": 0.1, "unit": "um"},
    {"name": "ring_shape", "label": "Ground ring outline", "part": "ring", "default": "square", "options": ["square", "octagon"]},
    {"name": "pgs_connect_ring", "label": "Connect PGS to ring", "part": "pgs", "default": False, "type": "boolean"},
    {"name": "ground_route_width", "label": "Ground routing width", "part": "ground_route", "default": 1, "min": 0.1, "max": 100, "step": 0.1, "unit": "um"},
    {"name": "ring_width", "label": "Ground ring width", "part": "ring", "default": 5, "min": 0.1, "max": 100, "step": 0.1, "unit": "um"},
]

# Shield sizes that follow the coil when a design leaves them blank (None): {name: distance beyond the outer edge of
# the outermost turn (outer_turn_extent), um}.  A number in the design is always used as it is.  A design file from before
# this (the key is missing) keeps the fixed default it had then (``import_default``).
AUTO_EXTENT_MARGIN = {f["name"]: float(f["auto"]["margin"]) for f in PARAMETER_SCHEMA if f.get("auto")}
FORMER_EXTENTS = {f["name"]: float(f["import_default"]) for f in PARAMETER_SCHEMA if f.get("auto")}
# Values of a new design.  DEFAULT_PARAMETERS is what the builders read for a key a design does not have: for these
# sizes the fixed value it was drawn with, as in a stored file.
DEFAULTS = dict(DEFAULT_PARAMETERS, **dict.fromkeys(AUTO_EXTENT_MARGIN))


def winding_bounds(geometry, extent=None):
    """Outline of the winding (coil frame): the square / octagon the turns are drawn in, around the coil centre.

    ``metrics.body_extent`` (outer half width) may also cover side returns and leads crossing below the turns; then the
    generator states the turns' own half width (``metrics.winding_extent``) or tags the turns (winding_turn).  Legs,
    lead crossovers, via landings outside the turns, TAP leads and shields are not part of it.  ``extent``: another half
    width to start from (Passive_TOP's coil_bounds start from body_extent)."""
    metrics = geometry.get('metrics') or {}
    if extent is None:
        extent = metrics.get('winding_extent', metrics.get('body_extent'))
    if not isinstance(extent, (int, float)) or extent <= 0:
        return None
    cx, cy = (metrics.get('octagonal_center') or [0.0, 0.0])[:2]
    box = [[cx - extent, cy - extent], [cx + extent, cy + extent]]
    points = [xy for poly in geometry.get('polygons', []) if poly.get('feature') == 'winding_turn' for xy in poly['points']]
    if points:
        turns = _bbox(points)
        box = [[max(box[0][0], turns[0]), max(box[0][1], turns[1])], [min(box[1][0], turns[2]), min(box[1][1], turns[3])]]
    return box


def outer_turn_extent(geometry):
    """Outer half width of the outermost turn (winding_bounds), None when the body was not drawn."""
    box = winding_bounds(geometry)
    if box is None:
        return None
    cx, cy = ((geometry.get('metrics') or {}).get('octagonal_center') or [0.0, 0.0])[:2]
    return round(max(cx - box[0][0], cy - box[0][1], box[1][0] - cx, box[1][1] - cy), 9)


def auto_extent(name, extent, grid=None):
    """The size ``name`` (pgs_extent / ring_extent) takes when left blank: ``extent`` (the outer half width of the
    outermost turn) plus its margin, rounded up to the drawing grid."""
    value = float(extent) + AUTO_EXTENT_MARGIN[name]
    if grid:
        value = math.ceil(value / grid - GRID_TOLERANCE) * grid
    return round(value, 9)


def fill_former_extents(parameters):
    """Give a stored design that has no pgs_extent / ring_extent key the size it was drawn with (in place).  None is
    not missing: it asks for the automatic size.  A legacy ``ring_gap`` keeps setting the ring."""
    for name, value in FORMER_EXTENTS.items():
        if name not in parameters and not (name == 'ring_extent' and 'ring_gap' in parameters):
            parameters[name] = value
    return parameters


def shield_extents(parameters, metrics=None, extent=None, grid=None):
    """{'pgs_extent', 'ring_extent'}: the sizes of a design as numbers (None: that shield is off, or the size is
    automatic and neither the drawn ``metrics`` nor ``extent``, the half width of the outermost turn, says how large
    the coil is)."""
    p, metrics = parameters or {}, metrics or {}
    pgs, ring, unused = shielding_state(p)
    out = {}
    for name, on in (('pgs_extent', pgs), ('ring_extent', ring)):
        value = p.get(name) if on else None
        if on and value in (None, ''):
            value = (metrics.get('auto_extents') or {}).get(name)
            edge = metrics.get('winding_extent', metrics.get('body_extent')) if extent is None else extent
            if value is None and edge is not None:
                value = auto_extent(name, edge, metrics.get('grid') or grid)
        out[name] = value
    return out


def shielding_state(parameters):
    """Absent switches preserve old designs; link is effective only with both."""
    p = parameters or {}
    pgs = p.get('pgs_enabled', True) is True
    ring = p.get('ring_enabled', True) is True
    return pgs, ring, pgs and ring and p.get('pgs_connect_ring', False) is True


def shielding_parameter_active(name, parameters):
    if name in ('pgs_enabled', 'ring_enabled'):
        return True
    pgs, ring, linked = shielding_state(parameters)
    if name == 'pgs_connect_ring':
        return pgs and ring
    if name.startswith('pgs_'):
        return pgs
    if name.startswith('ring_'):
        return ring
    if name.startswith('ground_route'):
        return linked
    return True


def shielding_role_active(role, parameters):
    pgs, ring, linked = shielding_state(parameters)
    return {'pgs': pgs, 'ring': ring, 'ground_route': linked}.get(role, True)


def _error(part, code, message, fields=None):
    return {"part": part, "code": code, "message": message, "fields": fields or []}


def _rule_number(rule, key):
    value = rule.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    return 0.0


def _spacing(rule, width, length, same_net=False):
    spacing = max(spacing_for(rule, width, length), _rule_number(rule, "min_diagonal_spacing"))
    if same_net:
        spacing = max(spacing, _rule_number(rule, "min_same_net_spacing"))
    return spacing


def _bbox(points):
    return [min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points)]


def _rect(box):
    x0, y0, x1, y1 = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(p, a, b, eps=1e-8):
    return abs(_cross(a, b, p)) < eps and min(a[0], b[0]) - eps <= p[0] <= max(a[0], b[0]) + eps and min(a[1], b[1]) - eps <= p[1] <= max(a[1], b[1]) + eps


def _segments_intersect(a, b, c, d):
    v1, v2, v3, v4 = _cross(a, b, c), _cross(a, b, d), _cross(c, d, a), _cross(c, d, b)
    if ((v1 > 0 and v2 < 0) or (v1 < 0 and v2 > 0)) and ((v3 > 0 and v4 < 0) or (v3 < 0 and v4 > 0)):
        return True
    return _on_segment(c, a, b) or _on_segment(d, a, b) or _on_segment(a, c, d) or _on_segment(b, c, d)


def _point_inside(p, polygon):
    inside = False
    for a, b in zip(polygon, polygon[1:] + polygon[:1]):
        if _on_segment(p, a, b):
            return True
        if (a[1] > p[1]) != (b[1] > p[1]):
            xx = (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]
            if p[0] < xx:
                inside = not inside
    return inside


def _point_segment_distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    den = dx * dx + dy * dy
    if den < 1e-20:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / den))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _edges(polygon):
    """Closed-polygon edges with their bounding boxes."""
    out = []
    for a, b in zip(polygon, polygon[1:] + polygon[:1]):
        out.append((a, b, min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])))
    return out


def polygon_distance(pa, pb, limit=None):
    """Exact segment distance for simple polygons; overlapping shapes return 0.

    Edge pairs whose bounding boxes are already farther apart than the best
    distance found (by more than the 1e-8 contact tolerance) cannot change
    the result and are skipped; the value returned is the same.  Polygons
    whose boxes are apart cannot overlap or touch, so the containment and
    intersection tests are skipped for them.  With ``limit`` the exact
    distance is only needed up to it: a result above ``limit`` may be any
    value above ``limit`` (callers that only compare against it).
    """
    ea, eb = _edges(pa), _edges(pb)
    apart = (min(e[2] for e in eb) - max(e[4] for e in ea) > 1e-7 or min(e[2] for e in ea) - max(e[4] for e in eb) > 1e-7 or
             min(e[3] for e in eb) - max(e[5] for e in ea) > 1e-7 or min(e[3] for e in ea) - max(e[5] for e in eb) > 1e-7)
    if not apart and (_point_inside(pa[0], pb) or _point_inside(pb[0], pa)):
        return 0.0
    best = float("inf") if limit is None else float(limit) + 1e-6
    for a, b, ax0, ay0, ax1, ay1 in ea:
        for c, d, cx0, cy0, cx1, cy1 in eb:
            gap = max(cx0 - ax1, ax0 - cx1, cy0 - ay1, ay0 - cy1)
            if gap - 1e-7 > best:
                continue
            if not apart and gap <= 1e-7 and _segments_intersect(a, b, c, d):
                return 0.0
            best = min(best, _point_segment_distance(a, c, d), _point_segment_distance(b, c, d),
                       _point_segment_distance(c, a, b), _point_segment_distance(d, a, b))
    return best


def polygons_touch(pa, pb, tolerance=1e-8, boxes=None):
    """polygon_distance(pa, pb) <= tolerance, with a bounding-box rejection first.

    ``boxes`` may carry the two precomputed _bbox values.
    """
    a, b = boxes or (_bbox(pa), _bbox(pb))
    if max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3]) > tolerance + 1e-7:
        return False
    return polygon_distance(pa, pb) <= tolerance


def via_required_box(via, side):
    """[x0, y0, x1, y1] of a native via's cut array plus its ``side`` enclosure.

    Computed exactly (Fractions of the written decimals), so float noise in
    the sum never moves the box past a metal edge.
    """
    enclosure = via["enclosures"][side] if "enclosures" in via else via[side + "_enclosure"]
    cut = [_exact(v) for v in via["cut_size"]]
    space = [_exact(v) for v in via["cut_spacing"]]
    cut_w = via["columns"] * cut[0] + (via["columns"] - 1) * space[0]
    cut_h = via["rows"] * cut[1] + (via["rows"] - 1) * space[1]
    x, y = [_exact(v) for v in via["origin"]]
    ex, ey = [_exact(v) for v in enclosure]
    return [x - cut_w / 2 - ex, y - cut_h / 2 - ey, x + cut_w / 2 + ex, y + cut_h / 2 + ey]


def _exact(value):
    """A coordinate as the exact decimal it was written as (no float noise)."""
    if isinstance(value, (Fraction, int)) and not isinstance(value, bool):
        return Fraction(value)
    return Fraction(repr(float(value)))


def rect_coverage(box, polygons):
    """Exact test that the union of ``polygons`` contains the rectangle ``box``.

    Returns (covered, indices of polygons that overlap the rectangle with
    positive area).  Polygons are simple, with 0/45/90-degree edges.  Every
    coordinate is taken as its exact decimal value and scaled to integers;
    edge crossings and sweep heights are exact rationals, so no tolerance or
    grid-size threshold is involved.  The rectangle is swept with horizontal
    lines: between consecutive event heights (rectangle edges, polygon
    vertices, edge-edge crossings and crossings of the rectangle's vertical
    sides) the order of all boundary positions is fixed, so the even-odd
    cross-sections at each strip's middle decide that whole strip.  Notches,
    slots and gaps of any positive width are therefore reported; shapes that
    only touch along a line still merge.
    """
    fx0, fy0, fx1, fy1 = [float(v) for v in box]
    margin = 1e-6 + 1e-9 * max(1.0, abs(fx0), abs(fy0), abs(fx1), abs(fy1))
    nearby = []
    for index, points in enumerate(polygons):
        bb = _bbox(points)
        if bb[2] >= fx0 - margin and bb[0] <= fx1 + margin and bb[3] >= fy0 - margin and bb[1] <= fy1 + margin:
            nearby.append(index)
    if not nearby:
        return False, []
    # Scale every exact decimal to a common integer unit.
    exact_box = [_exact(v) for v in box]
    exact_polys = {i: [[_exact(x), _exact(y)] for x, y in polygons[i]] for i in nearby}
    scale = 1
    for value in exact_box + [c for pts in exact_polys.values() for p in pts for c in p]:
        scale = scale * value.denominator // math.gcd(scale, value.denominator)
    x0, y0, x1, y1 = [int(v * scale) for v in exact_box]
    edges, near = [], []
    for index in nearby:
        points = [[int(x * scale), int(y * scale)] for x, y in exact_polys[index]]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        if max(xs) <= x0 or min(xs) >= x1 or max(ys) <= y0 or min(ys) >= y1:
            continue
        near.append(index)
        for a, b in zip(points, points[1:] + points[:1]):
            if a[1] != b[1]:
                edges.append((index, a, b))
    if not near:
        return False, []
    events = {Fraction(y0), Fraction(y1)}

    def add(y):
        if y0 < y < y1:
            events.add(Fraction(y))
    for unused, a, b in edges:
        add(a[1])
        add(b[1])
        if a[0] != b[0]:
            for x in (x0, x1):
                if min(a[0], b[0]) <= x <= max(a[0], b[0]):
                    add(Fraction(a[1]) + Fraction((x - a[0]) * (b[1] - a[1]), b[0] - a[0]))
    for i in range(len(edges)):
        a, b = edges[i][1], edges[i][2]
        for j in range(i):
            c, d = edges[j][1], edges[j][2]
            denominator = (b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0])
            if denominator == 0:
                continue
            numerator = (c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0])
            if denominator < 0:
                numerator, denominator = -numerator, -denominator
            if 0 <= numerator <= denominator:
                add(Fraction(a[1]) + Fraction(numerator * (b[1] - a[1]), denominator))
    levels = sorted(events)
    used = set()
    covered = True
    for low, high in zip(levels, levels[1:]):
        if high <= low:
            continue
        y = (low + high) / 2
        intervals = []
        for index in near:
            crossings = sorted(a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
                               for i_, a, b in edges if i_ == index and min(a[1], b[1]) < y < max(a[1], b[1]))
            for left, right in zip(crossings[0::2], crossings[1::2]):
                if right > x0 and left < x1:
                    intervals.append((left, right))
                    used.add(index)
        intervals.sort()
        reach = Fraction(x0)
        for left, right in intervals:
            if left > reach:
                break
            reach = max(reach, right)
        if reach < x1:
            covered = False
    return covered, sorted(used)


def _bbox_distance(a, b):
    return math.hypot(max(a[0] - b[2], b[0] - a[2], 0), max(a[1] - b[3], b[1] - a[3], 0))


def _line_intersection(a, av, b, bv):
    den = av[0] * bv[1] - av[1] * bv[0]
    if abs(den) < 1e-12:
        return [a[0], a[1]]
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = (dx * bv[1] - dy * bv[0]) / den
    return [a[0] + t * av[0], a[1] + t * av[1]]


def _stroke(points, width, join_style="miter"):
    """Butt-ended, exact Euclidean width with mitered 45/90 degree joins."""
    clean = []
    for point in points:
        if not clean or math.hypot(point[0] - clean[-1][0], point[1] - clean[-1][1]) > 1e-9:
            clean.append(point)
    if len(clean) < 2:
        raise ValueError("A path requires at least two distinct points")
    dirs = []
    for a, b in zip(clean[:-1], clean[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        dirs.append(((b[0] - a[0]) / length, (b[1] - a[1]) / length))
    sides = []
    for sign in (1, -1):
        offsets = [(-v[1] * width / 2 * sign, v[0] * width / 2 * sign) for v in dirs]
        edge = [[clean[0][0] + offsets[0][0], clean[0][1] + offsets[0][1]]]
        for i in range(1, len(clean) - 1):
            p = clean[i]
            a = [p[0] + offsets[i - 1][0], p[1] + offsets[i - 1][1]]
            b = [p[0] + offsets[i][0], p[1] + offsets[i][1]]
            # A straight bevel between 45-degree offsets introduces a 22.5-
            # degree edge at a 135-degree reversal. Keep the octilinear miter;
            # lead routing must avoid that reversal rather than mask it.
            edge.append(_line_intersection(a, dirs[i - 1], b, dirs[i]))
        edge.append([clean[-1][0] + offsets[-1][0], clean[-1][1] + offsets[-1][1]])
        sides.append(edge)
    return sides[0] + list(reversed(sides[1]))


def _octilinear_direction(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return (0, 0)
    if abs(dx) < 1e-9:
        return (0, 1 if dy > 0 else -1)
    if abs(dy) < 1e-9:
        return (1 if dx > 0 else -1, 0)
    if abs(abs(dx) - abs(dy)) < 1e-8:
        return (1 if dx > 0 else -1, 1 if dy > 0 else -1)
    raise ValueError("A path segment is neither horizontal, vertical, nor 45 degrees")


def _grid_centerline(points, grid):
    """Nearest integer-grid path subject to exact eight-direction constraints.

    Each vertex moves by at most one grid in each coordinate. Independently
    rounding diagonal endpoints does not preserve their supporting equation.
    A small dynamic program keeps those equations exact without accumulating
    rounding drift along a many-segment path. Mirrored candidates have the same
    order and cost, preserving left/right symmetry.
    """
    clean = []
    for point in points:
        if not clean or math.hypot(point[0] - clean[-1][0], point[1] - clean[-1][1]) > 1e-9:
            clean.append(point)
    if len(clean) < 2:
        raise ValueError("A path requires at least two distinct points")
    directions = [_octilinear_direction(a, b) for a, b in zip(clean, clean[1:])]

    def candidates(value):
        low, high = int(math.ceil(value - 1 - 1e-9)), int(math.floor(value + 1 + 1e-9))
        return sorted(range(low, high + 1), key=lambda v: ((v - value) ** 2, abs(v), v if value >= 0 else -v))

    choices = []
    for x, y in clean:
        x, y = x / grid, y / grid
        choices.append([(xx, yy, (xx - x) ** 2 + (yy - y) ** 2)
                        for xx in candidates(x) for yy in candidates(y)])
    states = [(8 * option[2], None) for option in choices[0]]
    history = [states]
    for index in range(1, len(clean)):
        direction = directions[index - 1]
        next_states = []
        weight = 8 if index == len(clean) - 1 else 1
        for x, y, cost in choices[index]:
            best = (float("inf"), None)
            for previous, (px, py, _) in enumerate(choices[index - 1]):
                dx, dy = x - px, y - py
                valid = (dx == 0 and dy == 0) or (
                    (dx == 0 if direction[0] == 0 else dx * direction[0] > 0) and
                    (dy == 0 if direction[1] == 0 else dy * direction[1] > 0) and
                    (direction[0] == 0 or direction[1] == 0 or abs(dx) == abs(dy)))
                candidate = states[previous][0] + weight * cost
                if valid and candidate < best[0] - 1e-12:
                    best = (candidate, previous)
            next_states.append(best)
        states = next_states
        history.append(states)
    selected = min(range(len(states)), key=lambda index: states[index][0])
    if not math.isfinite(states[selected][0]):
        raise ValueError("The path cannot be placed on the manufacturing grid within one grid per vertex")
    result = []
    for index in range(len(clean) - 1, -1, -1):
        result.append(list(choices[index][selected][:2]))
        selected = history[index][selected][1]
    result.reverse()
    return [point for index, point in enumerate(result) if index == 0 or point != result[index - 1]]


def _integer_intersection(first, second):
    a, b, c = first
    d, e, f = second
    determinant = a * e - b * d
    if determinant == 0:
        raise ValueError("Parallel supporting lines have no unique intersection")
    nx, ny = c * e - b * f, a * f - c * d
    if nx % determinant or ny % determinant:
        raise ValueError("Diagonal supporting lines require matching grid parity")
    return [nx // determinant, ny // determinant]


def _grid_offset_line(point, direction, width_units, side):
    nx, ny = -direction[1], direction[0]
    # Nearest diagonal support preserves physical width within one grid.
    offset = (int(round(width_units / math.sqrt(2)))
              if nx and ny else int(round(width_units / 2)))
    return (nx, ny, nx * point[0] + ny * point[1] + side * offset)


def _grid_cap_line(point, direction, offset_line=None, end=1):
    limit = direction[0] * point[0] + direction[1] * point[1]
    if direction[0] and direction[1] and offset_line is not None and (limit - offset_line[2]) % 2:
        # A half-grid cap would violate OA manufacturing grid. Extend outward
        # by at most grid/sqrt(2) so its parity matches the side boundaries.
        limit += end
    return (direction[0], direction[1], limit)


def _clean_grid_polygon(points):
    result = []
    for point in points:
        if not result or point != result[-1]:
            result.append(point)
    if len(result) > 1 and result[0] == result[-1]:
        result.pop()
    changed = True
    while changed and len(result) > 3:
        changed = False
        for index, point in enumerate(result):
            before, after = result[index - 1], result[(index + 1) % len(result)]
            if _cross(before, point, after) == 0 and _on_segment(point, before, after):
                result.pop(index)
                changed = True
                break
    return result


def _grid_stroke(points, width_units):
    """Mitered stroke using integer axis/diagonal supporting equations."""
    directions = [_octilinear_direction(a, b) for a, b in zip(points, points[1:])]
    sides = []
    for side in (1, -1):
        lines = [_grid_offset_line(point, direction, width_units, side)
                 for point, direction in zip(points, directions)]
        edge = [_integer_intersection(lines[0], _grid_cap_line(points[0], directions[0], lines[0], -1))]
        for index, point in enumerate(points[1:-1], 1):
            previous, following = directions[index - 1], directions[index]
            if previous == following:
                edge.append(_integer_intersection(lines[index], _grid_cap_line(point, following, lines[index])))
            elif previous == (-following[0], -following[1]):
                raise ValueError("A path reverses direction by 180 degrees")
            else:
                edge.append(_integer_intersection(lines[index - 1], lines[index]))
        edge.append(_integer_intersection(lines[-1], _grid_cap_line(points[-1], directions[-1], lines[-1])))
        sides.append(edge)
    return _clean_grid_polygon(sides[0] + list(reversed(sides[1])))


def _octilinear_grid_hull(points):
    """Convex join cover with exclusively integer axis/diagonal edges."""
    normals = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1))
    lines = []
    for nx, ny in normals:
        limit = max(nx * x + ny * y for x, y in points)
        if nx and ny and limit % 2:
            limit += 1
        lines.append((nx, ny, limit))
    vertices = []
    for index, first in enumerate(lines):
        for second in lines[index + 1:]:
            if first[0] * second[1] == first[1] * second[0]:
                continue
            point = _integer_intersection(first, second)
            if all(nx * point[0] + ny * point[1] <= limit for nx, ny, limit in lines):
                vertices.append(point)
    return _clean_grid_polygon([[int(x), int(y)] for x, y in _convex_hull(vertices)])


def _grid_join(before, point, after, width_units):
    first_direction, second_direction = _octilinear_direction(before, point), _octilinear_direction(point, after)
    candidates = []
    for side in (1, -1):
        first = _grid_offset_line(point, first_direction, width_units, side)
        second = _grid_offset_line(point, second_direction, width_units, side)
        candidates.extend([_integer_intersection(first, _grid_cap_line(point, first_direction, first)),
                           _integer_intersection(second, _grid_cap_line(point, second_direction, second, -1))])
        if first_direction != second_direction:
            candidates.append(_integer_intersection(first, second))
    return _octilinear_grid_hull(candidates)


def _convex_hull(points):
    points = sorted(set((float(x), float(y)) for x, y in points))
    lower, upper = [], []
    for point in points:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], point) <= 1e-12:
            lower.pop()
        lower.append(point)
    for point in reversed(points):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], point) <= 1e-12:
            upper.pop()
        upper.append(point)
    return [list(point) for point in lower[:-1] + upper[:-1]]


def _simple_polygon(poly):
    edges = list(zip(poly, poly[1:] + poly[:1]))
    for i, (a, b) in enumerate(edges):
        for j in range(i + 2, len(edges)):
            if i == 0 and j == len(edges) - 1:
                continue
            if _segments_intersect(a, b, edges[j][0], edges[j][1]):
                return False
    return True


def _native_pair(value, positive=False):
    """Native cut/enclosure vectors must be real finite geometry."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return False
    return all(isinstance(v, (float, int)) and not isinstance(v, bool) and
               math.isfinite(v) and (v > 0 if positive else v >= 0) for v in value)


def _chain(technology, source, target):
    adjacency = {}
    for via in technology.get("vias", []):
        if not isinstance(via, dict) or not all(isinstance(via.get(key), str) and via[key]
                                                for key in ("name", "lower", "upper")):
            continue
        if (not _native_pair(via.get("cut_size"), positive=True) or
                not all(_native_pair(via.get(key)) for key in
                        ("cut_spacing", "lower_enclosure", "upper_enclosure"))):
            continue
        if any(not isinstance(via.get(key), (list, tuple)) or len(via[key]) != 2 or
               any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v)
                   for v in via[key]) for key in ("lower_offset", "upper_offset", "origin_offset") if key in via):
            continue
        adjacency.setdefault(via["lower"], []).append((via["upper"], via))
        adjacency.setdefault(via["upper"], []).append((via["lower"], via))
    queue = deque([(source, [])])
    seen = {source}
    while queue:
        here, steps = queue.popleft()
        if here == target:
            return steps
        for nxt, via in adjacency.get(here, []):
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, steps + [via]))
    return None


class _UnionFind(object):
    def __init__(self, n):
        self.parent = list(range(n))

    def root(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a, b):
        a, b = self.root(a), self.root(b)
        if a != b:
            self.parent[b] = a


class GeometryBuilder(object):
    """Shared geometry/via contract for every passive-device body model."""
    def __init__(self, parameters, layers, technology, result=None):
        self.parameters = dict(DEFAULT_PARAMETERS)
        self.parameters.update(parameters or {})
        legacy_ring = "ring_extent" not in (parameters or {}) and "ring_gap" in (parameters or {})
        self.layers = dict(layers)
        self.technology = technology
        self.rules = {r["name"]: r for r in technology.get("layers", [])}
        self.grid = drawing_grid(technology)
        self.result = result or {"ok": False, "errors": [], "warnings": [], "parameters": self.parameters,
                                 "geometry": {"polygons": [], "vias": [], "ports": [], "bounds": [[0, 0], [0, 0]], "metrics": {}}}
        self.result["parameters"] = self.parameters
        self.result.setdefault("_legacy_ring_gap", legacy_ring)
        self.geometry = self.result["geometry"]
        self.errors = self.result["errors"]
        self.warnings = self.result["warnings"]
        for warning in missing_rule_warnings(technology, {metal for role, metal in self.layers.items() if shielding_role_active(role, self.parameters)}):
            if warning not in self.warnings:
                self.warnings.append(warning)

    def array_spacing(self, via):
        spacing = via.get("array_cut_spacing")
        if _native_pair(spacing):
            return spacing
        if "array_cut_spacing" in via:
            warning = _error("technology", "unverified_array_spacing",
                "Native via {} has no verified supplementary array-spacing rule; using its verified native cut spacing. Run foundry DRC after generation.".format(via["name"]), ["library"])
            if warning not in self.warnings:
                self.warnings.append(warning)
        return via["cut_spacing"]

    def rule_issue(self, part, code, message, fields=None):
        """Keep numeric foundry limits distinct from invalid physical topology."""
        issue = _error(part, code, message, fields)
        target = self.warnings if self.parameters.get("rule_policy", "strict") == "warn" else self.errors
        if issue not in target:
            target.append(issue)

    def ground_link_obstacles(self, side):
        """Shapes the PGS-to-ring link will occupy (postprocess_geometry), before it is drawn.

        [(metals, [x0, y0, x1, y1])]: the centre PGS-to-route stack at the
        origin (every metal of its native chain), the link itself on the route
        metal along the vertical (``top``) or horizontal (``right``) axis up to
        the ring, and the ring-end stack.  Used to keep a TAP lead off them.
        """
        route, ring, pgs = self.layers.get('ground_route'), self.layers.get('ring'), self.layers.get('pgs')
        if not shielding_state(self.parameters)[2] or route not in self.rules or ring not in self.rules \
                or pgs not in self.rules:
            return []
        out = []
        errors, warnings = len(self.errors), len(self.warnings)

        def landing(*args, **kwargs):
            # The same landings postprocess_geometry will draw (probing must not report anything).
            try:
                return self.landing_size(*args, **kwargs)
            finally:
                del self.errors[errors:], self.warnings[warnings:]
        chain = _chain(self.technology, pgs, route)
        if chain:
            metals = {metal for via in chain for metal in (via['lower'], via['upper'])}
            pad = landing(pgs, route, 2.0, 2.0) or (2.0, 2.0)
            out.append((metals, [-pad[0] / 2, -pad[1] / 2, pad[0] / 2, pad[1] / 2]))
        gw = float(self.parameters.get('ground_route_width', 1.))
        inner = self._ring_extent()
        end = inner + float(self.parameters.get('ring_width', 0) or 0) / 2
        out.append(({route}, [0, -gw / 2, end, gw / 2] if side == 'right' else [-gw / 2, 0, gw / 2, end]))
        chain = _chain(self.technology, route, ring)
        if chain:
            metals = {metal for via in chain for metal in (via['lower'], via['upper'])}
            pad = landing(route, ring, gw, vertical=side == 'right') or (gw, gw)
            out.append((metals, [end - pad[0] / 2, -pad[1] / 2, end + pad[0] / 2, pad[1] / 2] if side == 'right'
                        else [-pad[0] / 2, end - pad[1] / 2, pad[0] / 2, end + pad[1] / 2]))
        return out

    def _ring_extent(self):
        """Ring inner half size for the TAP leads, which are drawn before the ring.

        An automatic ring follows the outer edge of the coil, which the body reports only at the end: here it is
        read from the turns drawn so far and noted, and settle_auto_ring draws again when that was not the final size.
        """
        value = self.parameters.get('ring_extent')
        if value in (None, ''):
            coil = max([abs(x) for poly in self.geometry['polygons'] if poly.get('net') != 'GND' and poly.get('part') != 'tap'
                        for x, y in poly.get('points') or []] or [0.0])
            value = auto_extent('ring_extent', coil, self.grid)
            self.result.setdefault('_ring_probes', set()).add(value)
            return value
        # Invalid values are reported by the parameter check; geometry probes must not raise on them.
        try:
            return float(value)
        except (TypeError, ValueError):
            return 100.0

    def ground_conflict(self, rect, layer, width, side):
        """Whether a TAP shape (rect on ``layer``) would touch or crowd the future ground link."""
        spacing = _spacing(self.rules.get(layer, {}), width, 2 * self._ring_extent())
        for metals, box in self.ground_link_obstacles(side):
            if layer in metals and polygon_distance(_rect(rect), _rect(box)) + 1.5 * self.grid < spacing:
                return True
        return False

    def tap_exit_x(self, origin, width, reserve_axis=False, span=None):
        """Avoid the central ground via without changing its shielding.

        ``reserve_axis`` (a TAP of a self-symmetric winding leaving up the
        vertical axis): keep the TAP on the axis and move the PGS-to-ring link
        to the horizontal axis instead (postprocess_geometry) -- unless that
        link or the centre PGS stack would then touch the TAP lead (``span``:
        its vertical extent) on the TAP metal.  Otherwise the former
        behaviour: the link stays on the vertical axis and the TAP moves aside,
        far enough to clear the ring-end stack and, when the lead passes the
        origin on a metal of the centre stack, that stack too.
        """
        if not shielding_state(self.parameters)[2]:
            return origin[0]
        tap = self.layers.get('tap')
        low, high = sorted(span) if span else (origin[1], origin[1])
        if reserve_axis and not self.ground_conflict([origin[0] - width / 2, low, origin[0] + width / 2, high],
                                                     tap, width, 'right'):
            self.geometry.setdefault('metrics', {})['ground_route_side'] = 'right'
            return origin[0]
        route, ring = self.layers.get('ground_route'), self.layers.get('ring')
        if route not in self.rules or ring not in self.rules:
            return origin[0]
        pad = self.landing_size(route, ring, self.parameters.get('ground_route_width', 1.))
        if pad is None:
            return origin[0]
        spacing = _spacing(self.rules.get(self.layers.get('tap'), {}), width,
                           2 * self._ring_extent())
        needed = pad[0] / 2 + width / 2 + spacing + 4 * self.grid
        for metals, box in self.ground_link_obstacles('top')[:1]:
            if tap in metals and low <= box[3] and high >= box[1]:
                needed = max(needed, box[2] + width / 2 + spacing + 4 * self.grid)
        if abs(origin[0]) >= needed:
            return origin[0]
        exit_x = self.grid_ceil(needed)
        self.warnings.append(_error('tap', 'tap_ground_avoidance',
            'TAP exits at x={:.3f} um to clear the fixed centre-line ground-ring via; shielding geometry is retained.'.format(exit_x),
            ['center_tap', 'tap', 'ground_route']))
        return exit_x

    def snap(self, value):
        return round(round(float(value) / self.grid) * self.grid, 9)

    def add_polygon(self, points, layer, part, net, metadata=None, **extra):
        poly = {"points": [[self.snap(x), self.snap(y)] for x, y in points], "layer": layer, "part": part, "net": net}
        if metadata:
            poly.update(metadata)
        poly.update(extra)
        try:
            for a, c in zip(points, points[1:] + points[:1]):
                _octilinear_direction(a, c)
            integer_points = [[int(round(x / self.grid)), int(round(y / self.grid))] for x, y in poly["points"]]
            for a, c in zip(integer_points, integer_points[1:] + integer_points[:1]):
                dx, dy = c[0] - a[0], c[1] - a[1]
                if dx and dy and abs(dx) != abs(dy):
                    raise ValueError("Independent polygon rounding does not preserve its 45-degree edge")
        except ValueError as problem:
            self.errors.append(_error(part, "non_octilinear_polygon", str(problem)))
            poly["points"] = []
            return poly
        self.geometry["polygons"].append(poly)
        return poly

    def add_path(self, points, width, layer, part, net, whole=False, **extra):
        """Stroke a centreline.  ``whole``: one polygon whenever its outline is simple, also with a short end
        segment (crossover.py keeps every end clear of the mitres); otherwise such a path is split into strips."""
        rule = self.rules.get(layer, {})
        diagonal = any(abs(a[0] - b[0]) > 1e-8 and abs(a[1] - b[1]) > 1e-8 for a, b in zip(points, points[1:]))
        margin = self.grid * (math.sqrt(2) if diagonal else 1)
        minimum = max(_rule_number(rule, "min_width"), _rule_number(rule, "min_diagonal_width") if diagonal else 0)
        if width < minimum + margin or (_rule_number(rule, "max_width") > 0 and width > _rule_number(rule, "max_width") - margin):
            self.rule_issue(part, "metal_width", "Requested path width is outside the PDK width limits, including manufacturing-grid margin.", ["inner_width", "outer_width", "ground_route_width"])
        try:
            integer_points = _grid_centerline(points, self.grid)
            if len(integer_points) < 2:
                raise ValueError("The path collapses on the manufacturing grid")
            polygon = _grid_stroke(integer_points, width / self.grid)
        except ValueError as problem:
            self.errors.append(_error(part, "non_octilinear_centerline", str(problem), ["inner_width", "outer_width"]))
            return {"points": [], "layer": layer, "part": part, "net": net}

        def physical(vertices):
            return [[self.snap(x * self.grid), self.snap(y * self.grid)] for x, y in vertices]

        extra.update({"centerline": physical(integer_points), "width": width})
        short_jog = len(integer_points) > 2 and any(a[0] == c[0] and 0 < abs(a[1] - c[1]) * self.grid < width
                                                   for a, c in zip(integer_points, integer_points[1:]))
        if _simple_polygon(polygon) and (whole or not short_jog):
            return self.add_polygon(physical(polygon), layer, part, net, extra)
        # Short automatic jogs can make a miter outline fold over itself. Emit
        # its exact straight strips plus filled joins rather than a notch or a
        # self-intersecting OA polygon. Every strip retains its full width.
        created = []
        for a, c in zip(integer_points, integer_points[1:]):
            created.append(self.add_polygon(physical(_grid_stroke([a, c], width / self.grid)), layer, part, net, extra, path_piece="segment"))
        for a, pnt, c in zip(integer_points, integer_points[1:], integer_points[2:]):
            hull = _grid_join(a, pnt, c, width / self.grid)
            if len(hull) >= 3:
                created.append(self.add_polygon(physical(hull), layer, part, net, extra, path_piece="filled_join"))
        return created[0]

    def grid_ceil(self, value):
        """Round up to the drawing grid, ignoring float noise (17.92/0.005 = 3584.0000000000005)."""
        return round(math.ceil(float(value) / self.grid - GRID_TOLERANCE) * self.grid, 9)

    def on_grid(self, value):
        steps = float(value) / self.grid
        return abs(steps - round(steps)) <= GRID_TOLERANCE

    def landing_size(self, lower, upper, width, landing_length=None, winding=False, vertical=False):
        if winding and not self.on_grid(width):
            fields = [k for k, v in self.parameters.items() if k.endswith("width") and isinstance(v, (int, float))
                      and not isinstance(v, bool) and abs(float(v) - float(width)) < 1e-12] or ["width"]
            low = math.floor(float(width) / self.grid + GRID_TOLERANCE) * self.grid
            self.errors.append(_error("body", "off_grid_width",
                "Width {:g} um is not on the {:g} um manufacturing grid required for native-via landings; use {:g} or {:g} um.".format(
                    float(width), self.grid, round(low, 9), round(low + self.grid, 9)), fields))
            return None
        chain = _chain(self.technology, lower, upper)
        if not chain:
            self.errors.append(_error("crossing", "no_native_via_chain", "No usable native PDK via chain with verified cut size, spacing and enclosure connects the selected layers.", ["body", "crossing", "ground_route"]))
            return None
        pad_x, pad_y = float(landing_length or width), float(width)
        if vertical:
            # Landing on a vertical run (e.g. the side flank of a ring): the
            # two-cut direction and the landing length are along y.
            pad_x, pad_y = pad_y, pad_x
        for via in chain:
            for field in ("lower_offset", "upper_offset", "origin_offset"):
                if any(abs(float(v)) > 1e-9 for v in via.get(field, [0, 0])):
                    self.errors.append(_error("crossing", "unsupported_via_offset", "Non-zero native-via offsets are not supported by this generator.", ["body", "crossing", "ground_route"]))
                    return None
            sx, sy = self.array_spacing(via)
            ex = max(via["lower_enclosure"][0], via["upper_enclosure"][0])
            ey = max(via["lower_enclosure"][1], via["upper_enclosure"][1])
            if vertical:
                pad_x = max(pad_x, via["cut_size"][0] + 2 * ex + 2 * self.grid)
                pad_y = max(pad_y, 2 * via["cut_size"][1] + sy + 2 * ey + 2 * self.grid)
            else:
                pad_x = max(pad_x, 2 * via["cut_size"][0] + sx + 2 * ex + 2 * self.grid)
                pad_y = max(pad_y, via["cut_size"][1] + 2 * ey + 2 * self.grid)
            for metal in (via["lower"], via["upper"]):
                rule = self.rules.get(metal, {})
                minimum = _rule_number(rule, "min_width") + 2 * self.grid
                pad_x, pad_y = max(pad_x, minimum), max(pad_y, minimum)
                if vertical:
                    pad_y = max(pad_y, _rule_number(rule, "min_area") / pad_x)
                else:
                    pad_x = max(pad_x, _rule_number(rule, "min_area") / pad_y)
        return (self.grid_ceil(pad_x), self.grid_ceil(pad_y))

    def stack_cut_counts(self, lower, upper, width, landing_length=None, vertical=False):
        """{via_def: cuts} of the stack add_via_stack would draw for this width (nothing is drawn)."""
        dimensions = self.landing_size(lower, upper, width, landing_length, vertical=vertical)
        if dimensions is None:
            return {}
        px, py = dimensions
        out = {}
        for definition in _chain(self.technology, lower, upper):
            ex = max(definition["lower_enclosure"][0], definition["upper_enclosure"][0])
            ey = max(definition["lower_enclosure"][1], definition["upper_enclosure"][1])
            cx, cy = definition["cut_size"]
            sx, sy = self.array_spacing(definition)
            columns = int(math.floor((px - 2 * ex + sx + 1e-9) / (cx + sx)))
            rows = int(math.floor((py - 2 * ey + sy + 1e-9) / (cy + sy)))
            out[definition["name"]] = max(rows, 0) * max(columns, 0)
        return out

    def choose_array(self, via, net, share_limit=None):
        """How a new native via array relates to the placed ones: (shared, clash, conflicts).

        ``shared``: the array the stack uses instead of drawing ``via`` -- an identical one of the same net,
        else the nearest same-net array on the cut layer that ``via`` overlaps with misaligned cuts, if it
        lies within ``share_limit`` (None: any distance).  ``clash``: such an overlapping same-net array
        that may not be shared.  ``conflicts``: every array whose cuts would clash with ``via`` if it were
        drawn (other nets, spacing included).  add_via_stack and stack_clash both use this choice.
        """
        key = via_array_key(via)
        same = next((other for other in self.geometry["vias"] if via_array_key(other) == key
                     and other.get("net") == net), None)
        if same is not None:
            return same, None, []
        conflicts = [other for other in self.geometry["vias"]
                     if other.get("cut_layer") == via["cut_layer"] and via_cut_conflict(other, via)]
        overlapping = [other for other in conflicts if other.get("net") == net and _boxes_overlap(other["bbox"], via["bbox"])]
        distance = lambda other: math.hypot(other["origin"][0] - via["origin"][0], other["origin"][1] - via["origin"][1])
        shareable = [other for other in overlapping if share_limit is None or distance(other) <= share_limit + 1e-9]
        if shareable:
            return min(shareable, key=distance), None, []
        return None, (overlapping[0] if overlapping else None), conflicts

    def _stack_arrays(self, origin, lower, upper, width, part, net, landing_length=None, vertical=False):
        """(landing bbox, metals, [(definition, via dict or None if no cut fits)]) of a stack; nothing drawn."""
        dimensions = self.landing_size(lower, upper, width, landing_length, vertical=vertical)
        if dimensions is None:
            return None
        px, py = dimensions
        x, y = [self.snap(v) for v in origin]
        bbox = [[self.snap(x - px / 2), self.snap(y - py / 2)], [self.snap(x + px / 2), self.snap(y + py / 2)]]
        out = []
        for definition in _chain(self.technology, lower, upper):
            ex = max(definition["lower_enclosure"][0], definition["upper_enclosure"][0])
            ey = max(definition["lower_enclosure"][1], definition["upper_enclosure"][1])
            cx, cy = definition["cut_size"]
            sx, sy = self.array_spacing(definition)
            columns = int(math.floor((px - 2 * ex + sx + 1e-9) / (cx + sx)))
            rows = int(math.floor((py - 2 * ey + sy + 1e-9) / (cy + sy)))
            if min(rows, columns) < 1:
                out.append((definition, None, rows, columns))
                continue
            full_x = columns * cx + (columns - 1) * sx + 2 * ex
            full_y = rows * cy + (rows - 1) * sy + 2 * ey
            via = {"origin": [x, y], "bbox": [[self.snap(x - full_x / 2), self.snap(y - full_y / 2)], [self.snap(x + full_x / 2), self.snap(y + full_y / 2)]],
                "via_def": definition["name"], "rows": rows, "columns": columns, "lower": definition["lower"], "upper": definition["upper"], "cut_layer": definition.get("cut_layer"),
                "cut_size": definition["cut_size"], "cut_spacing": [sx, sy], "lower_enclosure": definition["lower_enclosure"], "upper_enclosure": definition["upper_enclosure"],
                "enclosures": {"lower": definition["lower_enclosure"], "upper": definition["upper_enclosure"]}, "part": part, "net": net}
            out.append((definition, via, rows, columns))
        return bbox, (px, py), out

    def stack_clash(self, origin, lower, upper, width, net, share_limit=0.0, landing_length=None, vertical=False):
        """Whether a stack at ``origin`` would draw an array whose cuts clash with a placed one, using the
        same choice as add_via_stack (choose_array): a shared array draws nothing.  Nothing is drawn."""
        built = self._stack_arrays(origin, lower, upper, width, "tap", net, landing_length, vertical)
        if built is None:
            return False
        for definition, via, rows, columns in built[2]:
            if via is None:
                continue
            same, clash, conflicts = self.choose_array(via, net, share_limit)
            if same is None and conflicts:
                return True
        return False

    def add_via_stack(self, origin, lower, upper, width, part, net, landing_length=None, vertical=False,
                      share_limit=None):
        """Native via arrays from ``lower`` to ``upper`` at ``origin`` with their landings.

        ``share_limit`` (um): a misaligned same-net array may be shared only when its origin lies within
        this distance (TAP stacks: the TAP's electrical contact must stay at its point); beyond it the
        stack keeps its own array and the clash is reported (via_cut_overlap / via_cut_spacing).
        """
        self.last_stack_vias = []          # the vias of this stack (new, or an identical one already there)
        built = self._stack_arrays(origin, lower, upper, width, part, net, landing_length, vertical)
        if built is None:
            return None
        bbox, (px, py), arrays = built
        x, y = [self.snap(v) for v in origin]
        metals = set()
        placed = self.last_stack_vias
        for definition, via, rows, columns in arrays:
            metals.update((definition["lower"], definition["upper"]))
            if via is None:
                self.errors.append(_error(part, "via_array_fit", "A native via cannot fit the calculated landing.", ["inner_width", "outer_width", "ground_route_width"]))
                continue
            if rows * columns > MAX_CUTS_PER_ARRAY:
                self.errors.append(_error(part, "array_too_large", "A native via array exceeds the 10,000-cut limit; reduce width or shorten the via chain.", ["inner_width", "outer_width", "ground_route_width"]))
            # Two stacks through the same metals at one point must not place the same native via twice
            # (an identical same-net array is shared), nor overlap a same-net array with misaligned cuts
            # (cut width and spacing rules): the overlapping landings already join the metals, so the nearest such array
            # is shared -- within ``share_limit`` of the origin when given (TAP contacts), else the clash is
            # an error of this stack.  Other nets stay separate: validate_geometry reports the short.
            same, clash, unused = self.choose_array(via, net, share_limit)
            if same is not None and via_array_key(same) != via_array_key(via):
                record = dict(via_def=via["via_def"], origin=via["origin"], used=same["origin"], part=part)
                shared = self.geometry.setdefault("metrics", {}).setdefault("shared_via_arrays", [])
                if record not in shared:
                    shared.append(record)
            if same is None:
                if clash is not None:
                    code = via_cut_conflict(clash, via)
                    self.errors.append(dict(_error(part, code,
                        "The {} array at {} would clash with the {} array at {} ({}); sharing it would move the "
                        "contact by more than {:.3f} um.".format(via["via_def"], via["origin"], clash["via_def"],
                                                                 clash["origin"], code, share_limit),
                        ["tap", "inner_diameter", "leg_pair_gap"]), **({"tap_shape": "stack"} if part == "tap" else {})))
            if same is not None:
                placed.append(same)
                continue
            self.geometry["vias"].append(via)
            placed.append(via)
        for metal in sorted(metals):
            rule = self.rules.get(metal, {})
            short_edge = min(px, py)
            if short_edge < _rule_number(rule, "min_width") + self.grid or (_rule_number(rule, "max_width") > 0 and short_edge > _rule_number(rule, "max_width") - self.grid) or px * py < _rule_number(rule, "min_area"):
                fields = ["ground_route_width", "ground_route", "ring"] if part == "pgs" else ["inner_width", "outer_width", "body", "crossing"]
                self.rule_issue(part, "landing_width", "The native-via landing on {} violates its metal width or minimum-area limits.".format(metal), fields)
            self.add_polygon(_rect([bbox[0][0], bbox[0][1], bbox[1][0], bbox[1][1]]), metal, part, net, landing=True, width=short_edge, feature="via_landing")
        return {"bbox": bbox, "width": px, "height": py, "vias": placed}


def via_array_key(via):
    """Everything that makes two native via arrays the same object (net aside)."""
    number = lambda value: round(float(value), 9)
    return (via.get("via_def"), via.get("lower"), via.get("upper"), via.get("cut_layer"),
            tuple(number(v) for v in via.get("origin", [])), int(via.get("rows", 0)), int(via.get("columns", 0)),
            tuple(number(v) for v in via.get("cut_size", [])), tuple(number(v) for v in via.get("cut_spacing", [])),
            tuple(number(v) for corner in via.get("bbox", []) for v in corner))


def _boxes_overlap(a, b):
    return min(a[1][0], b[1][0]) > max(a[0][0], b[0][0]) and min(a[1][1], b[1][1]) > max(a[0][1], b[0][1])


def _cut_grid(via):
    """(first cut centre x, y, pitch x, y, columns, rows, cut w, h) of a native via array."""
    cx, cy = (float(v) for v in via["cut_size"])
    sx, sy = (float(v) for v in via["cut_spacing"])
    columns, rows = int(via["columns"]), int(via["rows"])
    px, py = cx + sx, cy + sy
    ox, oy = (float(v) for v in via["origin"])
    return ox - (columns - 1) * px / 2, oy - (rows - 1) * py / 2, px, py, columns, rows, cx, cy


def via_cut_conflict(a, b, tol=1e-6):
    """How the cuts of two arrays on one cut layer clash: None, 'via_cut_overlap' or 'via_cut_spacing'.

    Coincident cuts (aligned grids, e.g. two centred arrays of even counts at one point) are not a
    conflict; a cut overlapping or touching a cut of the other array that is not the same cut, or
    closer than the smaller cut spacing of the two arrays, is.  Checked cut by cut near the overlap.
    """
    if a.get("cut_layer") != b.get("cut_layer") or not a.get("cut_size") or not b.get("cut_size"):
        return None
    # Per direction: x spacing between cuts side by side, y spacing between cuts one above the other; a
    # diagonal pair (no common projection) must lie outside the ellipse with those half-axes (the snapshot
    # carries no separate corner-to-corner rule).  The smaller spacing of the two arrays applies.
    nx = min(float(a["cut_spacing"][0]), float(b["cut_spacing"][0]))
    ny = min(float(a["cut_spacing"][1]), float(b["cut_spacing"][1]))
    need = max(nx, ny)
    (ax0, ay0), (ax1, ay1) = a["bbox"]
    (bx0, by0), (bx1, by1) = b["bbox"]
    if min(ax1, bx1) - max(ax0, bx0) < -need or min(ay1, by1) - max(ay0, by0) < -need:
        return None
    x0, y0, px, py, columns, rows, cw, ch = _cut_grid(a)
    bx, by, bpx, bpy, bcolumns, brows, bw, bh = _cut_grid(b)
    window = (max(ax0, bx0) - need - max(cw, bw), max(ay0, by0) - need - max(ch, bh),
              min(ax1, bx1) + need + max(cw, bw), min(ay1, by1) + need + max(ch, bh))
    worst = None
    for j in range(brows):
        y = by + j * bpy
        if y < window[1] or y > window[3]:
            continue
        for i in range(bcolumns):
            x = bx + i * bpx
            if x < window[0] or x > window[2]:
                continue
            ic = min(max(int(round((x - x0) / px)), 0), columns - 1)
            jc = min(max(int(round((y - y0) / py)), 0), rows - 1)
            for jj in (jc - 1, jc, jc + 1):
                if jj < 0 or jj >= rows:
                    continue
                for ii in (ic - 1, ic, ic + 1):
                    if ii < 0 or ii >= columns:
                        continue
                    ux, uy = x0 + ii * px, y0 + jj * py
                    if abs(ux - x) < tol and abs(uy - y) < tol and abs(cw - bw) < tol and abs(ch - bh) < tol:
                        continue                       # the same cut
                    gx = abs(ux - x) - (cw + bw) / 2
                    gy = abs(uy - y) - (ch + bh) / 2
                    if gx <= tol and gy <= tol:
                        return "via_cut_overlap"
                    if gy <= tol:
                        short = gx + tol < nx           # side by side: x spacing
                    elif gx <= tol:
                        short = gy + tol < ny           # one above the other: y spacing
                    elif nx <= tol or ny <= tol:
                        # A zero spacing on one axis: the ellipse degenerates to a segment on the other axis,
                        # which a pair apart on both axes never meets.
                        short = False
                    else:
                        short = (gx / nx) ** 2 + (gy / ny) ** 2 < 1 - tol
                    if short:
                        worst = "via_cut_spacing"
    return worst


def validate_geometry(geometry, technology, expected_windings=None, rule_policy="strict", warnings=None):
    """Independently screen same-layer shorts/clearance and native via coverage."""
    errors = []
    numeric_issues = warnings if rule_policy == "warn" and warnings is not None else errors
    polys = geometry.get("polygons", [])
    vias = geometry.get("vias", [])
    rules = {layer["name"]: layer for layer in technology.get("layers", [])}
    grid = drawing_grid(technology)
    decimal_grid = Decimal(str(grid))
    placed = set()
    for via in vias:
        key = via_array_key(via)
        if key in placed:
            errors.append(_error(via.get("part", "body"), "duplicate_via",
                                 "Native via {} is placed twice at {}.".format(key[0], list(key[4])), []))
        placed.add(key)
    # Cut-level check of arrays on one cut layer (a TAP stack array half a pitch off a crossover
    # array broke cut width and spacing rules while every metal shape was clean).
    for i, a in enumerate(vias):
        for b in vias[i + 1:]:
            if via_array_key(a) == via_array_key(b):
                continue                               # reported as duplicate_via
            clash = via_cut_conflict(a, b)
            if clash:
                errors.append(_error(a.get("part", "body"), clash,
                    "Native vias {} at {} and {} at {} ({}) have {} on {}: their cut grids are not aligned.".format(
                        a.get("via_def"), list(a.get("origin", [])), b.get("via_def"), list(b.get("origin", [])),
                        b.get("part", "body"), "overlapping cuts" if clash == "via_cut_overlap" else
                        "cuts closer than the cut spacing", a.get("cut_layer")), []))

    def check_coordinates(points, closed, part, label):
        integers = []
        for point in points:
            values = [Decimal(str(value)) / decimal_grid for value in point]
            if any(value != value.to_integral_value() for value in values):
                errors.append(_error(part, "manufacturing_grid", "{} contains a coordinate outside the exact manufacturing grid.".format(label)))
                return
            integers.append([int(value) for value in values])
        if closed is None:
            return
        following = integers[1:] + integers[:1] if closed else integers[1:]
        for first, second in zip(integers, following):
            dx, dy = second[0] - first[0], second[1] - first[1]
            if dx and dy and abs(dx) != abs(dy):
                errors.append(_error(part, "non_octilinear_edge", "{} contains an edge outside the exact 0/45/90-degree directions.".format(label)))
                return

    for poly in polys:
        check_coordinates(poly["points"], True, poly["part"], "Metal polygon")
        if poly.get("centerline"):
            check_coordinates(poly["centerline"], False, poly["part"], "Path centreline")
    for via in vias:
        check_coordinates(via["bbox"], None, via["part"], "Via bounding box")
        check_coordinates([via["origin"]], None, via["part"], "Via origin")
    for port in geometry.get("ports", []):
        check_coordinates(port["bbox"], None, port.get("part", "legs"), "Port bounding box")
    # Coordinate snapping can reduce a diagonal separation of one net by up to sqrt(2)*grid.  Different nets get no
    # such allowance: the coordinates are exact, and so is the spacing they are held against.
    tolerance = grid * 1.5 + 1e-8
    boxes = [_bbox(p["points"]) for p in polys]
    uf = _UnionFind(len(polys))
    for i, poly in enumerate(polys):
        if not _simple_polygon(poly["points"]):
            errors.append(_error(poly["part"], "self_intersection", "A generated polygon intersects itself; increase its dimensions or clearance."))
        for j in range(i):
            other = polys[j]
            if poly["layer"] != other["layer"]:
                continue
            # All PGS branches intentionally meet their diagonal spines; equal
            # pitch and analytical minimum-arm spacing screen their geometry.
            if (poly["net"] == other["net"] == "GND" and poly["part"] == other["part"] == "pgs" and
                    poly.get("feature") in ("arm", "spine") and other.get("feature") in ("arm", "spine")):
                continue
            rule = rules.get(poly["layer"], {})
            width = max(float(poly.get("width", 0)), float(other.get("width", 0)))
            parallel_length = max(boxes[i][2] - boxes[i][0], boxes[i][3] - boxes[i][1],
                                  boxes[j][2] - boxes[j][0], boxes[j][3] - boxes[j][1])
            clearance = _spacing(rule, width, parallel_length, poly["net"] == other["net"])
            if _bbox_distance(boxes[i], boxes[j]) > clearance + tolerance:
                continue
            # Only distances below the clearance are reported or acted on.
            distance = polygon_distance(poly["points"], other["points"], limit=clearance + tolerance)
            if poly["net"] == other["net"]:
                intentional_ground_port = geometry.get("metrics", {}).get("pgs_connect_ring") and (poly.get("landing") or other.get("landing"))
                if {poly["part"], other["part"]} == {"pgs", "ring"} and distance <= 1e-8 and not intentional_ground_port:
                    errors.append(_error("ring", "pgs_ring_contact", "PGS touches the ring on the same metal, creating an unintended closed shielding path; increase ring extent or select another metal.", ["ring_extent", "ring"]))
                if distance <= 1e-8:
                    uf.union(i, j)
                # These pieces are the strips and filled joins of one path.
                # Their apparent pairwise gap lies inside the connecting strip;
                # applying spacing to its internal decomposition is incorrect.
                elif (distance + tolerance < clearance and not (
                      (poly.get("path_piece") and other.get("path_piece") and
                       poly.get("centerline") == other.get("centerline") and
                       poly.get("feature") == other.get("feature")) or
                      (poly.get("connector_id") and poly.get("connector_id") == other.get("connector_id") and
                       ((poly.get("landing") and other.get("path_piece")) or
                        (other.get("landing") and poly.get("path_piece")))))):
                    numeric_issues.append(_error(poly["part"], "same_net_spacing", "Separated shapes on {} for net {} are {:.3f} um apart; the required clearance is {:.3f} um.".format(poly["layer"], poly["net"], distance, clearance)))
                continue
            if distance <= 1e-8:
                part = "ring" if "ring" in (poly["part"], other["part"]) else poly["part"]
                errors.append(_error(part, "same_layer_short", "On {}, nets {} and {} touch or overlap.".format(poly["layer"], poly["net"], other["net"]), ["ring_extent", "ring"] if part == "ring" else []))
                # Which shapes collide (tap_lead auto falls back only when a TAP lead is one of them).
                errors[-1]["sources"] = sorted({str("tap_contact" if (poly.get("feature") == "via_landing" and (poly.get("tap_terminal") or poly.get("section") == "tap_mid")) else poly.get("feature") or poly["part"]) + "/" + str(poly["part"]),
                                                str("tap_contact" if (other.get("feature") == "via_landing" and (other.get("tap_terminal") or other.get("section") == "tap_mid")) else other.get("feature") or other["part"]) + "/" + str(other["part"])})
            elif distance + 1e-6 < clearance:
                numeric_issues.append(_error(poly["part"], "metal_spacing", "On {}, nets {} and {} are {:.3f} um apart; the required clearance is {:.3f} um.".format(poly["layer"], poly["net"], other["net"], distance, clearance)))
                numeric_issues[-1]["sources"] = sorted({str("tap_contact" if (poly.get("feature") == "via_landing" and (poly.get("tap_terminal") or poly.get("section") == "tap_mid")) else poly.get("feature") or poly["part"]) + "/" + str(poly["part"]),
                                                        str("tap_contact" if (other.get("feature") == "via_landing" and (other.get("tap_terminal") or other.get("section") == "tap_mid")) else other.get("feature") or other["part"]) + "/" + str(other["part"])})
            if len(errors) > 30:
                return errors, {}
    for via in vias:
        by_layer = {}
        for layer in (via["lower"], via["upper"]):
            candidates = [i for i, poly in enumerate(polys) if poly["layer"] == layer and poly["net"] == via["net"]]
            covered, used = rect_coverage(via_required_box(via, "lower" if layer == via["lower"] else "upper"),
                                          [polys[i]["points"] for i in candidates])
            # Exact: the cut array plus enclosure must lie inside the union of
            # this net's metal on the layer; a notch or slot of any width fails.
            matches = [candidates[k] for k in used] if covered else []
            if not covered:
                errors.append(_error(via["part"], "via_coverage", "Native via {} has incomplete metal enclosure on {}.".format(via["via_def"], layer)))
            by_layer[layer] = matches
        for left in by_layer.get(via["lower"], []):
            for right in by_layer.get(via["upper"], []):
                uf.union(left, right)
    components = {}
    for net in (expected_windings if expected_windings is not None else geometry.get("metrics", {}).get("expected_windings", ("P", "S"))):
        nodes = [i for i, poly in enumerate(polys) if poly["net"] == net]
        roots = {uf.root(i) for i in nodes}
        components[net] = len(roots)
        if len(roots) != 1:
            errors.append(_error("body", "disconnected_winding", "Winding {} has {} disconnected regions; exactly one is required.".format(net, len(roots))))
    if geometry.get("metrics", {}).get("pgs_connect_ring"):
        ground_roots = []
        for port in geometry.get("ports", []):
            if port["name"] not in ("GND_PGS", "GND_RING"):
                continue
            point = [(port["bbox"][0][k] + port["bbox"][1][k]) / 2 for k in (0, 1)]
            matches = [i for i, poly in enumerate(polys) if poly["net"] == "GND" and poly["layer"] == port["layer"] and _point_inside(point, poly["points"])]
            ground_roots.append({uf.root(i) for i in matches})
        if len(ground_roots) != 2 or not ground_roots[0].intersection(ground_roots[1]):
            errors.append(_error("pgs", "ground_disconnected", "The requested PGS-to-ring routing is physically disconnected.", ["pgs_connect_ring", "ground_route"]))
    return errors, components


def _pgs_fillet_rise(rule, grid):
    """Grid steps of the 45-degree PGS arm/spine fillet, and whether its rule is verified.

    An orthogonal arm meeting a 45-degree spine leaves a 45-degree notch: an
    acute angle and a spine edge closer than the 45-degree spacing rule to the
    arm. The fillet edge is perpendicular to the spine; its length is at least
    the PDK diagonal spacing (falling back to plain minimum spacing).
    """
    diagonal = _rule_number(rule, "min_diagonal_spacing")
    required = max(diagonal / math.sqrt(2), _rule_number(rule, "min_spacing"))
    return int(math.ceil(required / grid - GRID_TOLERANCE)) + 1, diagonal > 0


def _pgs_arm_outline(t, end, width, spine, rise, grid):
    """First-quadrant horizontal PGS arm outline in integer grid units.

    ``spine`` is the spine polygon in the same frame (integer units). The arm
    keeps its butt-ended strip, starts on the spine centreline and carries a
    right-angled fillet against the spine's lower 45-degree edge, so the
    merged shield has no corner below 90 degrees. Returns None when the
    fillet cannot fit on the spine or arm: a stub shorter than its fillet
    would leave sub-minimum jogs, so that arm is omitted (with a warning).
    """
    line = _grid_centerline([[t, t], [end, t]], grid)
    centre, stop = line[0][1], line[-1][0]
    half = int(round(width / grid / 2))
    bottom, top = centre - half, centre + half
    edge = max(x - y for x, y in spine)          # lower spine edge: x - y = edge
    cap = max(x + y for x, y in spine)           # spine end cap: x + y = cap
    knee = top + rise                            # fillet/spine contact height
    if edge < 1 or half < 1 or 2 * knee + edge > cap:
        return None
    inner = bottom + max(1, min(edge, knee - bottom - 1) // 2)
    corner = knee + edge + rise                  # fillet foot on the arm top edge
    if not bottom < inner < knee or corner >= stop:
        return None
    return [[inner, bottom], [stop, bottom], [stop, top], [corner, top],
            [knee + edge, knee], [knee, knee], [inner, inner]], line


def validate_shielding(p):
    """Type/option/range errors of the active PGS, ring and ground-route
    parameters of a complete parameter dict (numbers coerced in place).
    Needs no PDK: postprocess_geometry and flux_api.check share it."""
    errors = []
    for name in ('pgs_enabled', 'ring_enabled'):
        if not isinstance(p[name], bool):
            errors.append(_error('pgs' if name.startswith('pgs') else 'ring', 'parameter_type',
                                 '{} must be true or false.'.format(name), [name]))
    if errors:
        return errors
    for entry in PARAMETER_SCHEMA:
        if entry["part"] not in ("pgs", "ring", "ground_route"):
            continue
        key = entry["name"]
        if not shielding_parameter_active(key, p):
            continue
        if entry.get("optional") and p[key] in (None, ""):
            p[key] = None
            continue
        if entry.get("type") == "boolean":
            if not isinstance(p[key], bool):
                errors.append(_error(entry["part"], "parameter_type", "{} must be true or false.".format(key), [key]))
            continue
        if entry.get("options"):
            if p[key] not in entry["options"]:
                errors.append(_error(entry["part"], "invalid_option", "Unsupported {} option.".format(key), [key]))
            continue
        try:
            if isinstance(p[key], bool):
                raise ValueError()
            p[key] = float(p[key])
            if not math.isfinite(p[key]) or not entry["min"] <= p[key] <= entry["max"]:
                raise ValueError()
        except (TypeError, ValueError, OverflowError):
            errors.append(_error(entry["part"], "parameter_range", "{} must be between {} and {} um.".format(key, entry["min"], entry["max"]), [key]))
    return errors


def postprocess_geometry(result, layers, technology, body_extent=None, expected_windings=("P", "S"), winding_extent=None):
    """Add independent shield/ring/ground routing and validate any body model.

    Input is a body-only result with the usual polygons/vias/ports contract.
    ``body_extent`` is the coil's outer apothem/half-width, excluding terminals.  A generator whose body_extent also
    covers leads (a crossing below the turns) passes the outer half width of its outermost turn as ``winding_extent``.
    Legacy ring_gap is imported once; saved physical ring_extent stays fixed.
    A blank pgs_extent / ring_extent follows the outermost turn (automatic_extents): the size drawn is in
    ``metrics.auto_extents``, the parameter stays blank.
    """
    b = GeometryBuilder(result.get("parameters", {}), layers, technology, result)
    p, geometry, errors = b.parameters, b.geometry, b.errors
    if body_extent is not None:
        geometry.setdefault("metrics", {}).setdefault("body_extent", body_extent)
    errors.extend(validate_shielding(p))
    if errors:
        result.pop('_legacy_ring_gap', None)
        return result
    pgs_enabled, ring_enabled, linked = shielding_state(p)
    for role in ("pgs", "ring"):
        if shielding_role_active(role, p) and layers.get(role) not in b.rules:
            errors.append(_error(role, "unknown_layer", "Select a verified PDK metal for {}.".format(role), [role]))
    if errors:
        result.pop("_legacy_ring_gap", None)
        return result
    extent = float(body_extent if body_extent is not None else geometry.get("metrics", {}).get("body_extent", 0))
    if result.pop("_legacy_ring_gap", False) and ring_enabled:
        try:
            if isinstance(p["ring_gap"], bool):
                raise ValueError()
            p["ring_gap"] = float(p["ring_gap"])
            if not math.isfinite(p["ring_gap"]) or not 0.1 <= p["ring_gap"] <= 200:
                raise ValueError()
        except (TypeError, ValueError, OverflowError):
            errors.append(_error("ring", "parameter_range", "Legacy ring_gap must be between 0.1 and 200 um.", ["ring_extent"]))
            return result
        p["ring_extent"] = extent + p["ring_gap"]
        b.warnings.append(_error("ring", "legacy_ring_import", "Legacy ring clearance was imported as a fixed physical ring extent.", ["ring_extent"]))
    if winding_extent is not None and winding_extent < extent - 1e-9:
        geometry["metrics"]["winding_extent"] = float(winding_extent)
    turns = outer_turn_extent(geometry) or extent
    if turns < extent - 1e-9:
        geometry["metrics"]["winding_extent"] = turns
    auto, raised = automatic_extents(geometry, p, layers, technology)
    if raised:
        b.warnings.append(raised)
    if auto:
        p = dict(p, **auto)
        geometry["metrics"]["auto_extents"] = auto
    else:       # sizes given as numbers: the metrics, which are part of the geometry hash, stay as they always were
        geometry["metrics"].pop("winding_extent", None)
    used_body_metals = {poly["layer"] for poly in geometry["polygons"] if poly.get("net") != "GND"}
    if not used_body_metals or any(metal not in b.rules for metal in used_body_metals):
        errors.append(_error("body", "unknown_body_metal", "The body uses an unknown or empty metal stack."))
    elif pgs_enabled and not all(b.rules[metal].get("order_verified", b.technology.get("order_verified", True))
                 for metal in used_body_metals | {layers["pgs"]}):
        warning = _error("pgs", "unverified_layer_order",
            "The PDK does not expose a verified physical metal order. The PGS-below-body check is unavailable; verify the selected stack in the PDK before signoff.", ["pgs", "body"])
        if warning not in b.warnings:
            b.warnings.append(warning)
    elif pgs_enabled and b.rules[layers["pgs"]]["order"] >= min(b.rules[metal]["order"] for metal in used_body_metals):
        errors.append(_error("pgs", "pgs_layer_order", "PGS metal must be below every body and via-landing metal.", ["pgs"]))
    spine_width = p["pgs_width"] if p["pgs_spine_width"] is None else p["pgs_spine_width"]
    for key, width, role, diagonal in (("pgs_width", p["pgs_width"], "pgs", True), ("pgs_spine_width", spine_width, "pgs", True), ("ring_width", p["ring_width"], "ring", p["ring_shape"] == "octagon")):
        if not shielding_role_active(role, p):
            continue
        rule = b.rules[layers[role]]
        minimum = max(_rule_number(rule, "min_width"), _rule_number(rule, "min_diagonal_width") if diagonal else 0)
        margin = b.grid * (math.sqrt(2) if diagonal else 1)
        if width < minimum + margin or (_rule_number(rule, "max_width") > 0 and width > _rule_number(rule, "max_width") - margin):
            b.rule_issue(role, "metal_width", "{} is outside the PDK width limits, including grid margin.".format(key), [key])
    if pgs_enabled:
        pgs_rule = b.rules[layers["pgs"]]
        fillet_rise, diagonal_verified = _pgs_fillet_rise(pgs_rule, b.grid)
        if not diagonal_verified:
            warning = _error("pgs", "pgs_diagonal_spacing_unverified",
                "Metal {} has no minimum 45-degree spacing rule; PGS arm/spine fillets use the orthogonal minimum spacing. Verify the spine corners with foundry DRC.".format(layers["pgs"]),
                ["pgs", "pgs_spacing"])
            if warning not in b.warnings:
                b.warnings.append(warning)
        # The fillet raises each arm's spine contact by fillet_rise grid steps,
        # which the next arm must still clear.
        clearance = _spacing(pgs_rule, max(p["pgs_width"], spine_width), 2 * p["pgs_extent"], True) + fillet_rise * b.grid
        if p["pgs_spacing"] < clearance + 2 * b.grid:
            b.rule_issue("pgs", "pgs_spacing", "PGS arm spacing must be at least {:.4f} um.".format(clearance + 2 * b.grid), ["pgs_spacing"])
    if ring_enabled and p["ring_extent"] <= turns + b.grid:
        errors.append(_error("ring", "ring_enclosure", "The ring inner extent must exceed the body outline; change the ring explicitly.", ["ring_extent"]))
    if pgs_enabled and p["pgs_extent"] / (p["pgs_width"] + p["pgs_spacing"]) > 250:
        errors.append(_error("pgs", "pgs_arm_limit", "PGS is too dense: at most 250 arm pairs per quadrant are supported.", ["pgs_extent", "pgs_spacing"]))
    if errors:
        return result

    count = 0
    if pgs_enabled:
        pw, pe = p["pgs_width"], p["pgs_extent"]
        shape = p["pgs_shape"]
        b.add_polygon(_rect([-1, -1, 1, 1]), layers["pgs"], "pgs", "GND", group="PGS", feature="center")
        geometry["ports"].append({"name": "GND_PGS", "layer": layers["pgs"], "bbox": [[-1, -1], [1, 1]], "net": "GND", "part": "pgs"})
        if shape == "square":
            tmax = pe - spine_width / (2 * math.sqrt(2))
        elif shape == "circle":
            tmax = math.sqrt(pe * pe - spine_width * spine_width / 4) / math.sqrt(2)
        else:
            tmax = pe / math.sqrt(2)
        first = max(1 + pw / 2 + p["pgs_spacing"], pw + p["pgs_spacing"])
        pitch = pw + p["pgs_spacing"]
        count = omitted = 0
        for sx, sy in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
            spine = b.add_path([[0, 0], [sx * tmax, sy * tmax]], spine_width, layers["pgs"], "pgs", "GND", group="PGS", feature="spine")
            # Arms are built once in a first-quadrant frame (u, v) and mapped
            # back, so every quadrant and both arm directions mirror exactly.
            spine_units = [[int(round(x / b.grid)), int(round(y / b.grid))] for x, y in spine.get("points", [])]
            # (to world, to local) for horizontal and vertical arms.
            frames = ((lambda u, v: (sx * u, sy * v), lambda x, y: [sx * x, sy * y]),
                      (lambda u, v: (sx * v, sy * u), lambda x, y: [sy * y, sx * x]))
            t = first
            while t < tmax - pw:
                end = pe
                if shape == "octagon":
                    end = min(pe, math.sqrt(2) * pe - t - pw / 2)
                elif shape == "circle":
                    end = math.sqrt(max(0, pe * pe - (t + pw / 2) ** 2))
                end = math.floor((end + 1e-10) * 10) / 10
                min_length = max(pw, _rule_number(b.rules[layers["pgs"]], "min_area") / pw)
                if end > t + min_length:
                    for frame, local in frames:
                        outline = (_pgs_arm_outline(t, end, pw, [local(x, y) for x, y in spine_units], fillet_rise, b.grid)
                                   if spine_units else None)
                        if outline is None:
                            omitted += 1
                            continue
                        points, line = outline
                        b.add_polygon([[frame(u, v)[0] * b.grid, frame(u, v)[1] * b.grid] for u, v in points],
                                      layers["pgs"], "pgs", "GND", group="PGS", feature="arm", width=pw, endpoint_step=0.1,
                                      centerline=[[b.snap(frame(u, v)[0] * b.grid), b.snap(frame(u, v)[1] * b.grid)] for u, v in line])
                        count += 1
                t += pitch
        if omitted:
            b.warnings.append(_error("pgs", "pgs_arm_fillet_fit",
                "{} PGS arms were omitted: their 45-degree spine fillet does not fit on the spine or the arm.".format(omitted),
                ["pgs_width", "pgs_spine_width", "pgs_spacing", "pgs_extent"]))
    if ring_enabled:
        ri, ro = p["ring_extent"], p["ring_extent"] + p["ring_width"]
        for points in _ring_outlines(ri, ro, p["ring_shape"]):
            b.add_polygon(points, layers["ring"], "ring", "GND", group="GND_RING", width=p["ring_width"])
        geometry["ports"].append({"name": "GND_RING", "layer": layers["ring"], "bbox": [[b.snap(-p["ring_width"] / 2), b.snap(ri)], [b.snap(p["ring_width"] / 2), b.snap(ro)]], "net": "GND", "part": "ring"})
    geometry["metrics"].update({"expected_windings": list(expected_windings), "body_extent": extent,
        "body_metals": sorted(used_body_metals), "pgs_enabled": pgs_enabled, "ring_enabled": ring_enabled,
        "ring_inner_radius": ri if ring_enabled else None, "ring_outer_radius": ro if ring_enabled else None,
        "actual_ring_body_gap": ri - (turns if "ring_extent" in auto else extent) if ring_enabled else None,
        "ring_shape": p["ring_shape"] if ring_enabled else None, "pgs_arm_count": count,
        "pgs_arms_omitted": omitted if pgs_enabled else None,
        "pgs_fillet_leg": round(fillet_rise * b.grid * math.sqrt(2), 6) if pgs_enabled else None,
        "pgs_pitch": pitch if pgs_enabled else None, "pgs_spine_width": spine_width if pgs_enabled else None,
        "pgs_shape": shape if pgs_enabled else None, "actual_pgs_extent": None, "pgs_connect_ring": linked})
    if p.get("pgs_connect_ring") is True and not (pgs_enabled and ring_enabled):
        b.warnings.append(_error("ground_route", "ground_link_inactive",
            "PGS-to-ring connection is inactive because one or both shields are disabled; its saved setting is retained.",
            ["pgs_enabled", "ring_enabled", "pgs_connect_ring"]))
    if linked:
        route = layers.get("ground_route")
        if route not in b.rules:
            errors.append(_error("pgs", "unknown_ground_route", "Select a verified metal for the ground routing.", ["ground_route"]))
        elif route == layers["pgs"] or route in used_body_metals:
            errors.append(_error("pgs", "ground_route_conflict", "Ground routing metal must differ from PGS and every body/via-landing metal.", ["ground_route"]))
        elif route == layers["ring"]:
            errors.append(_error("pgs", "ground_route_ring_same_layer", "Ground routing and ring must use different metals to provide a native via at both endpoints.", ["ground_route", "ring"]))
        else:
            centre_size = b.landing_size(layers["pgs"], route, 2.0, 2.0)
            ring_size = b.landing_size(route, layers["ring"], p["ground_route_width"],
                                       vertical=geometry.get("metrics", {}).get("ground_route_side") == "right")
            if centre_size and (centre_size[0] > 2 + 1e-8 or centre_size[1] > 2 + 1e-8):
                errors.append(_error("pgs", "center_via_fit", "The central native via stack cannot fit the fixed 2 x 2 um PGS square; select another routing metal.", ["ground_route"]))
            # Normally up the vertical axis to the top of the ring.  A generator
            # whose centre TAP leaves up that axis reserves it
            # (metrics.ground_route_side = 'right'): the link then runs along
            # the horizontal axis to the right flank of the ring instead.
            side = geometry.get("metrics", {}).get("ground_route_side", "top")
            across = 0 if side == "right" else 1
            if ring_size and ring_size[across] > p["ring_width"] + 1e-8:
                errors.append(_error("ring", "ring_via_fit", "Ring width must be at least {:.3f} um to contain the endpoint via stack.".format(ring_size[across]), ["ring_width", "ground_route", "ring"]))
            if not errors:
                side, vertical, problem = _ground_link_place(b, p, side, route, layers["ring"], ri)
                target = _ground_link_target(b, side, ri + p["ring_width"] / 2)
                b.add_path([[0, 0], target], p["ground_route_width"], route, "pgs", "GND", feature="ground_route")
                b.add_via_stack([0, 0], layers["pgs"], route, 2.0, "pgs", "GND", 2.0)
                b.add_via_stack(target, route, layers["ring"], p["ground_route_width"], "pgs", "GND", vertical=vertical)
                geometry["metrics"]["ground_route_side"] = side
                if problem:
                    errors.append(problem)
    elif pgs_enabled and ring_enabled:
        b.warnings.append(_error("pgs", "pgs_ground_connection", "PGS and ring are separate physical conductors; connect the two ground pins in the parent layout if required."))
    if pgs_enabled:
        pgs_points = [xy for poly in geometry["polygons"] if poly["part"] == "pgs" and poly.get("feature") not in ("ground_route", "via_landing") for xy in poly["points"]]
        geometry["metrics"]["actual_pgs_extent"] = max(abs(v) for xy in pgs_points for v in xy)
        outside = any(max(abs(x), abs(y)) > pe + b.grid + 1e-8 for x, y in pgs_points)
        if shape == "octagon":
            outside = outside or any(abs(x) + abs(y) > math.sqrt(2) * pe + 2 * b.grid + 1e-8 for x, y in pgs_points)
        if shape == "circle":
            outside = outside or any(math.hypot(x, y) > pe + 2 * b.grid + 1e-8 for x, y in pgs_points)
        if outside:
            errors.append(_error("pgs", "pgs_outline", "PGS metal exceeds the selected physical outline.", ["pgs_extent", "pgs_width", "pgs_spine_width"]))
    total_cuts = sum(v["rows"] * v["columns"] for v in geometry["vias"])
    geometry["metrics"].update({"native_cut_count": total_cuts, "via_array_count": len(geometry["vias"]), "grid": b.grid})
    if total_cuts > MAX_TOTAL_CUTS:
        errors.append(_error("crossing", "array_too_large", "The design exceeds the 50,000 native-cut limit.", ["inner_width", "outer_width", "ground_route_width"]))
    boxes = [_bbox(poly["points"]) for poly in geometry["polygons"]]
    if boxes:
        geometry["bounds"] = [[min(box[0] for box in boxes), min(box[1] for box in boxes)], [max(box[2] for box in boxes), max(box[3] for box in boxes)]]
    # Terminals specify a small source face at their real conductor boundary.
    # TAPs retain their winding net, and are independent extraction terminals.
    for port in geometry["ports"]:
        port.setdefault("kind", "ground" if port.get("net") == "GND" else "signal")
        port.setdefault("winding", port.get("net"))
        if "access_direction" not in port:
            port["access_direction"] = "top" if port["bbox"][0][1] > 0 else "bottom"
        if port["kind"] != "ground":
            port.setdefault("endpoint", "positive" if port["name"].endswith("1") else "negative")
    diagnostics, components = validate_geometry(geometry, technology,
        rule_policy=p.get("rule_policy", "strict"), warnings=b.warnings)
    errors.extend(diagnostics)
    geometry["metrics"]["winding_components"] = components
    b.warnings.append(_error("body", "signoff_required", "Generated geometry and native-via coverage were checked; foundry DRC and RF verification are still required."))
    result["ok"] = not errors
    return result


def _ring_outlines(ri, ro, shape):
    """The four pieces of a ground ring between the half sizes ``ri`` and ``ro``."""
    if shape == "square":
        return [_rect(box) for box in ([-ro, ri, ro, ro], [-ro, -ro, ro, -ri], [-ro, -ri, -ri, ri], [ri, -ri, ro, ri])]
    ai, ao = (math.sqrt(2) - 1) * ri, (math.sqrt(2) - 1) * ro
    piece = [[0, ri], [ai, ri], [ri, ai], [ri, 0], [ro, 0], [ro, ao], [ao, ro], [0, ro]]
    out = []
    for unused in range(4):
        out.append(piece)
        piece = [[-y, x] for x, y in piece]
    return out


def automatic_extents(geometry, parameters, layers, technology):
    """({name: size} of the active shield sizes left blank, warning or None).

    The outermost turn plus the margin.  Leads that turn, cross or change metal below the turns may lie there on the
    ring metal: the ring then takes the smallest size that keeps the PDK spacing to them, and the warning says so.
    Legs and TAP leads run on past any ring and do not count."""
    p = parameters
    edge, grid = outer_turn_extent(geometry), drawing_grid(technology)
    if edge is None:
        return {}, None
    sizes = {name: auto_extent(name, edge, grid) for name in AUTO_EXTENT_MARGIN
             if p.get(name) is None and shielding_parameter_active(name, p)}
    if "ring_extent" not in sizes:
        return sizes, None
    metal, width = layers.get("ring"), float(p["ring_width"])
    rule = next((layer for layer in technology.get("layers", []) if layer.get("name") == metal), {})
    diagonal = p.get("ring_shape") == "octagon"

    def reach(points):
        return max(max(abs(x), abs(y), (abs(x) + abs(y)) / math.sqrt(2) if diagonal else 0) for x, y in points)
    pins = min([reach(port["bbox"]) for port in geometry.get("ports", [])
                if port.get("net") != "GND" and "tap" not in (port.get("part"), port.get("kind"))] or [float("inf")])
    leads = [poly for poly in geometry.get("polygons", []) if poly["layer"] == metal and poly.get("net") != "GND"
             and poly.get("part") not in ("legs", "tap") and poly.get("points") and reach(poly["points"]) < pins - grid]
    ring, cause = sizes["ring_extent"], None
    for unused in range(len(leads) + 1):
        pieces = _ring_outlines(ring, ring + width, p.get("ring_shape"))
        clash = None
        for poly in leads:
            space = _spacing(rule, max(width, float(poly.get("width", 0))), 2 * (ring + width))
            if any(polygon_distance(piece, poly["points"], limit=space) < space - 1e-6 for piece in pieces):
                clash = max(clash or 0, reach(poly["points"]) + space)
                cause = poly
        if clash is None:
            break
        ring = round(math.ceil(clash / grid - GRID_TOLERANCE) * grid + (grid if diagonal else 0), 9)
    if cause is None:
        return sizes, None
    sizes["ring_extent"] = ring
    return sizes, _error("ring", "auto_ring_raised", "The automatic ring is {:g} um from the outermost turn, not {:g}: a lead of net {} "
        "lies there on the ring metal {}.  Another ring metal keeps {:g} um.".format(
            round(ring - edge, 3), AUTO_EXTENT_MARGIN["ring_extent"], cause.get("net"), metal, AUTO_EXTENT_MARGIN["ring_extent"]),
        ["ring_extent", "ring"])


_LINK_SIDES = {"top": (0, 1), "right": (1, 0), "left": (-1, 0), "bottom": (0, -1)}


def _ground_link_target(builder, side, radius):
    radius = builder.snap(radius)
    return [direction * radius for direction in _LINK_SIDES[side]]


def _ground_link_blockers(builder, p, side, vertical, route, ring, radius):
    """[(missing distance, polygon)] of other nets closer than the PDK spacing to the PGS-to-ring link on ``side``
    (its route and the via stack on the ring); None: the stack has no native vias.  The missing distance is how far
    a shape beside the link has to move away, also when it overlaps."""
    x, y = _ground_link_target(builder, side, radius)
    width = p["ground_route_width"]
    size = builder.landing_size(route, ring, width, vertical=vertical)
    if size is None:
        return None
    pad = [builder.snap(x - size[0] / 2), builder.snap(y - size[1] / 2), builder.snap(x + size[0] / 2), builder.snap(y + size[1] / 2)]
    metals = {metal for via in _chain(builder.technology, route, ring) or [] for metal in (via["lower"], via["upper"])}
    shapes = [(metal, pad, min(size)) for metal in metals]
    shapes.append((route, [min(0, x) - width / 2, min(0, y) - width / 2, max(0, x) + width / 2, max(0, y) + width / 2], width))
    found = []
    for poly in builder.geometry["polygons"]:
        if poly.get("net") == "GND":
            continue
        box = _bbox(poly["points"])
        for metal, rect, wide in shapes:
            if poly["layer"] != metal:
                continue
            length = max(box[2] - box[0], box[3] - box[1], rect[2] - rect[0], rect[3] - rect[1])
            need = _spacing(builder.rules.get(metal, {}), max(float(poly.get("width", 0)), wide), length)
            if _bbox_distance(box, rect) >= need - 1e-6:
                continue
            distance = polygon_distance(poly["points"], _rect(rect), limit=need)
            if distance < need - 1e-6:
                along = 0 if side in ("top", "bottom") else 1
                found.append((need - max(box[along] - rect[along + 2], rect[along] - box[along + 2])
                              if distance <= 1e-8 else need - distance, poly))
    return found


def linked_ring_width(parameters, layers, technology):
    """The ring width (um, on the drawing grid) the PGS-to-ring link needs with these metals; None without a link or
    when the metals cannot give one."""
    route, ring = (layers or {}).get("ground_route"), (layers or {}).get("ring")
    if not shielding_state(parameters)[2] or not route or not ring or route == ring:
        return None
    builder = GeometryBuilder({k: v for k, v in (parameters or {}).items() if v is not None}, layers, technology)
    if route not in builder.rules or ring not in builder.rules:
        return None
    size = builder.landing_size(route, ring, float(builder.parameters["ground_route_width"]))
    return builder.grid_ceil(max(size)) if size and not builder.errors else None


def _ground_link_place(builder, p, side, route, ring, inner):
    """(side, vertical, error or None): where the PGS-to-ring link lands on the ring.

    Its usual place when that is clear of the legs, else the two vias turned (a narrower landing, when the ring is
    wide enough for it), else another flank of the ring.  A TAP lead in the way is left to the TAP rules."""
    centre = inner + p["ring_width"] / 2
    usual = side == "right"
    blockers = _ground_link_blockers(builder, p, side, usual, route, ring, centre)
    if not blockers or any(poly.get("part") == "tap" for unused, poly in blockers):
        return side, usual, None
    others = [(side, not usual)] + [(name, name in ("right", "left")) for name in _LINK_SIDES if name != side]
    for name, vertical in others:
        size = builder.landing_size(route, ring, p["ground_route_width"], vertical=vertical)
        if size and size[1 if name in ("top", "bottom") else 0] <= p["ring_width"] + 1e-8 and \
                _ground_link_blockers(builder, p, name, vertical, route, ring, centre) == []:
            return name, vertical, None
    ways, fields = [], ["pgs_connect_ring", "ground_route"]
    turned = builder.landing_size(route, ring, p["ground_route_width"], vertical=not usual)
    depth = turned[0 if usual else 1] if turned else 0
    if depth > p["ring_width"] and _ground_link_blockers(builder, p, side, not usual, route, ring, inner + depth / 2) == []:
        ways.append("ring_width at least {:g} um".format(builder.grid_ceil(depth)))
        fields.append("ring_width")
    missing, blocker = max(blockers, key=lambda item: item[0])
    if all(poly.get("part") == "legs" for unused, poly in blockers) and p.get("terminal_gap") is not None:
        ways.append("terminal_gap at least {:g} um".format(builder.grid_ceil(p["terminal_gap"] + 2 * missing)))
        fields.append("terminal_gap")
    ways.append("another ground routing or ring metal, or pgs_connect_ring off")
    return side, usual, _error("ground_route", "ground_link_room",
        "The PGS-to-ring link is {:.3f} um too close to net {} on {}, and no other place on the ring is free.  Needed: "
        "{}.".format(missing, blocker["net"], blocker["layer"], "; or ".join(ways)), fields)


def settle_auto_ring(draw, parameters, layers, technology):
    """``draw(parameters)``, drawn once more when an automatic ring was not where the TAP leads were planned.

    The TAP leads are placed before the outer edge of the coil is known (GeometryBuilder._ring_extent); when their
    guess of the ring differs from the ring drawn, the body is drawn again with that ring size given."""
    result = draw(parameters)
    probes = result.pop('_ring_probes', None) if isinstance(result, dict) else None
    if not probes or not shielding_parameter_active('ring_extent', parameters):
        return result

    def automatic(drawn):
        return automatic_extents(drawn.get('geometry') or {}, parameters, layers, technology)
    sizes, raised = automatic(result)
    if not sizes:
        # stopped at the TAP leads: the coil alone, without shields, gives its edge
        sizes, raised = automatic(draw(dict(parameters, pgs_enabled=False, ring_enabled=False)))
    ring = sizes.get('ring_extent')
    if ring is None or all(abs(value - ring) < 1e-9 for value in probes):
        return result
    result = draw(dict(parameters, ring_extent=ring))
    result.pop('_ring_probes', None)
    result['parameters']['ring_extent'] = None
    result['geometry']['metrics'].setdefault('auto_extents', {})['ring_extent'] = ring
    if raised:
        result['warnings'].append(raised)
    return result


def __getattr__(name):
    # names structure packs install here (structure_packs extend) are looked up after loading the packs
    import structure_rules
    return structure_rules.lazy_extension(__name__, name)
