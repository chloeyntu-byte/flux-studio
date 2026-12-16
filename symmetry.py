"""Projected symmetry measured on drawn geometry (coplanar structure pack documentation, section 3).

Criterion (the same one the tests apply independently): every winding shape
with a centreline, except via landings, contributes its centreline and width;
layers are ignored (the two bridges of a crossover are on different metals).
Centrelines are compared as maximal collinear runs on the drawing grid, which
is independent of how a path was split into polygons.

* self:   each winding's runs are invariant under x -> -x (the leg-pair axis);
* mirror: x -> -x or y -> -y maps the primary's runs onto the secondary's.

Tags: both 'full', only self 'self', only mirror 'mirror', neither 'none'.
TAP routes count (they belong to their winding's net); ground shapes do not.
"""
import math

TAGS = {'full': (True, True), 'self': (True, False), 'mirror': (False, True), 'none': (False, False)}


def tag_of(self_sym, mirror):
    return 'full' if self_sym and mirror else 'self' if self_sym else 'mirror' if mirror else 'none'


def _segments(geometry, net, grid, taps=True):
    out = []
    for poly in geometry.get('polygons', []):
        if poly.get('net') != net or not poly.get('centerline') or poly.get('landing'):
            continue
        if not taps and poly.get('part') == 'tap':
            continue
        width = int(round(float(poly.get('width', 0)) / grid))
        points = [(int(round(x / grid)), int(round(y / grid))) for x, y in poly['centerline']]
        out.extend((width, a, c) for a, c in zip(points, points[1:]) if a != c)
    return out


def _canonical(segments, sx=1, sy=1):
    """Maximal collinear runs {(width, direction, offset, start, stop)}."""
    lines = {}
    for width, a, c in segments:
        a, c = (sx * a[0], sy * a[1]), (sx * c[0], sy * c[1])
        dx, dy = c[0] - a[0], c[1] - a[1]
        g = math.gcd(abs(dx), abs(dy))
        ux, uy = dx // g, dy // g
        if ux < 0 or (ux == 0 and uy < 0):
            ux, uy = -ux, -uy
        offset = uy * a[0] - ux * a[1]
        t0, t1 = sorted((ux * a[0] + uy * a[1], ux * c[0] + uy * c[1]))
        lines.setdefault((width, ux, uy, offset), []).append((t0, t1))
    runs = set()
    for key, intervals in lines.items():
        step = key[1] * key[1] + key[2] * key[2]          # one grid step along the run
        intervals.sort()
        start, stop = intervals[0]
        for t0, t1 in intervals[1:]:
            if t0 <= stop + step:
                stop = max(stop, t1)
            else:
                runs.add(key + (start, stop))
                start, stop = t0, t1
        runs.add(key + (start, stop))
    return frozenset(runs)


def measure(geometry, grid, nets=None):
    """'full' / 'self' / 'mirror' / 'none' of the drawn windings.

    ``nets`` defaults to P and S when both are drawn, else the single
    non-ground net (an inductor: 'self' or 'none').
    """
    if nets is None:
        drawn = {poly.get('net') for poly in geometry.get('polygons', []) if poly.get('centerline')}
        nets = ('P', 'S') if {'P', 'S'} <= drawn else tuple(sorted(n for n in drawn if n and n != 'GND'))
    keys = {net: _segments(geometry, net, grid) for net in nets}
    canon = {net: _canonical(segments) for net, segments in keys.items()}
    self_sym = all(canon[net] == _canonical(keys[net], sx=-1) for net in nets)
    if len(nets) != 2:
        return tag_of(self_sym, False)
    p, s = nets
    mirror = canon[s] in (_canonical(keys[p], sx=-1), _canonical(keys[p], sy=-1))
    return tag_of(self_sym, mirror)


def combine(intent, measured):
    """Design-intent tag degraded to what the geometry actually shows (never upgraded)."""
    a, b = TAGS.get(intent, (False, False)), TAGS.get(measured, (False, False))
    return tag_of(a[0] and b[0], a[1] and b[1])
