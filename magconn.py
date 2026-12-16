"""Winding connectivity of real metal: every winding is exactly one conductor component with
all its pins on it, windings are not shorted to each other or to grounds, every conductor component belongs to a
winding or a declared ground / context net, and no via cut dangles.

Conductors are the drawing shapes of the metal layers only (the native stream map's ``drawing`` LPP);
pin / label purposes never conduct, they only attach a pin name to the conductor under
the label point.  A via cut joins the conductors it overlaps with positive area on both of its layers.

Two engines read the same inputs:

* ``flux-exact`` (no dependency): exact polygon overlap by a slab (trapezoid) decomposition -- non-overlapping
  convex pieces of any simple polygon -- and Sutherland-Hodgman clipping; shapes on one metal are joined when
  they share area or an edge of positive length; a corner-only touch is no connection.  Flux's own GDS reader
  (BOUNDARY / SREF / AREF / TEXT / native property-1 pins).
* ``shapely`` (optional; gdstk reads the GDS when installed): per-layer union with the same rules.

Nets are attributed from the Flux geometry: an interior point of every Flux polygon of a net locates the real
component it belongs to.  The report names the engine (``method``) and the GDS reader.
"""
import math
import struct
from pathlib import Path

EPS = 1e-9          # tolerance on coordinates (the engines work on integer nm, see SCALE)
SCALE = 1000        # um -> nm: every engine works on the integer database grid (exact for 0/45/90 degree edges)
AREA_MIN = 1.0      # nm^2: shapes that only touch share no area (the smallest real overlap on a 5 nm grid is 12.5)
EDGE_MIN = 5.0      # nm: a shared edge joins two shapes when at least one 5 nm grid step long (both engines)
GROUND_PARTS = ('pgs', 'ring', 'ground_route')


# --------------------------------------------------------------------------------------------- exact geometry
def _clean(points):
    pts = [tuple(map(float, p)) for p in points]
    if len(pts) > 1 and abs(pts[0][0] - pts[-1][0]) < EPS and abs(pts[0][1] - pts[-1][1]) < EPS:
        pts = pts[:-1]
    out = []
    for p in pts:
        if not out or abs(p[0] - out[-1][0]) > EPS or abs(p[1] - out[-1][1]) > EPS:
            out.append(p)
    return out


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def area(points):
    pts = list(points)
    return sum(pts[i - 1][0] * pts[i][1] - pts[i][0] * pts[i - 1][1] for i in range(len(pts))) / 2.0


def trapezoids(points):
    """Exact decomposition of a simple polygon into non-overlapping convex pieces (CCW quads / triangles): the
    polygon is cut into horizontal slabs at every vertex height; inside a slab no edge starts or ends, so the
    crossings of the slab's mid line pair up (even-odd) into trapezoids bounded by two edges."""
    pts = _clean(points)
    if len(pts) < 3:
        return []
    edges = [(pts[i - 1], pts[i]) for i in range(len(pts)) if abs(pts[i - 1][1] - pts[i][1]) > EPS]
    ys = sorted({p[1] for p in pts})
    out = []
    for y0, y1 in zip(ys, ys[1:]):
        if y1 - y0 <= EPS:
            continue
        ym = (y0 + y1) / 2
        rows = []
        for a, b in edges:
            lo, hi = (a, b) if a[1] < b[1] else (b, a)
            if lo[1] <= ym <= hi[1]:
                def x_at(y, lo=lo, hi=hi):
                    return lo[0] + (hi[0] - lo[0]) * (y - lo[1]) / (hi[1] - lo[1])
                rows.append((x_at(ym), x_at(y0), x_at(y1)))
        rows.sort()
        for left, right in zip(rows[0::2], rows[1::2]):
            quad = [(left[1], y0), (right[1], y0), (right[2], y1), (left[2], y1)]
            quad = _clean(quad)
            if len(quad) >= 3 and abs(area(quad)) > EPS:
                out.append(quad)
    return out


def _clip(subject, convex):
    """Sutherland-Hodgman: convex ``subject`` clipped by a CCW convex polygon."""
    out = list(subject)
    for i in range(len(convex)):
        a, b = convex[i - 1], convex[i]
        if not out:
            return []
        src, out = out, []
        for j in range(len(src)):
            p, q = src[j - 1], src[j]
            pin, qin = _cross(a, b, p) >= -EPS, _cross(a, b, q) >= -EPS
            if qin:
                if not pin:
                    out.append(_intersect(p, q, a, b))
                out.append(q)
            elif pin:
                out.append(_intersect(p, q, a, b))
    return out


def _intersect(p, q, a, b):
    d1 = _cross(a, b, p)
    d2 = _cross(a, b, q)
    t = d1 / (d1 - d2) if d1 != d2 else 0.0
    return (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)


def _qbox(q):
    xs, ys = [p[0] for p in q], [p[1] for p in q]
    return min(xs), min(ys), max(xs), max(ys)


def overlap_area(a, b, pieces_a=None, pieces_b=None):
    """Exact shared area of two simple polygons (sum over their convex pieces)."""
    pa = pieces_a if pieces_a is not None else trapezoids(a)
    pb = pieces_b if pieces_b is not None else trapezoids(b)
    total = 0.0
    boxes_b = [_qbox(q) for q in pb]
    for qa in pa:
        ba = _qbox(qa)
        for qb, bb in zip(pb, boxes_b):
            if ba[0] >= bb[2] or bb[0] >= ba[2] or ba[1] >= bb[3] or bb[1] >= ba[3]:
                continue
            total += abs(area(_clip(qa, qb)))
    return total


def edge_contact(a, b):
    """Longest collinear shared boundary length of two polygons."""
    pa, pb = _clean(a), _clean(b)
    best = 0.0
    for i in range(len(pa)):
        p, q = pa[i - 1], pa[i]
        length = math.hypot(q[0] - p[0], q[1] - p[1])
        if length < EPS:
            continue
        ux, uy = (q[0] - p[0]) / length, (q[1] - p[1]) / length
        for j in range(len(pb)):
            r, s = pb[j - 1], pb[j]
            if abs(_cross(p, q, r)) / length > 1e-7 or abs(_cross(p, q, s)) / length > 1e-7:
                continue
            t0 = (r[0] - p[0]) * ux + (r[1] - p[1]) * uy
            t1 = (s[0] - p[0]) * ux + (s[1] - p[1]) * uy
            lo, hi = max(0.0, min(t0, t1)), min(length, max(t0, t1))
            best = max(best, hi - lo)
    return best


def point_in(point, points, boundary=True):
    x, y = point
    pts = _clean(points)
    inside = False
    for i in range(len(pts)):
        (x0, y0), (x1, y1) = pts[i - 1], pts[i]
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg > 0 and abs(_cross((x0, y0), (x1, y1), (x, y))) / seg < 1e-7 and \
                min(x0, x1) - 1e-7 <= x <= max(x0, x1) + 1e-7 and min(y0, y1) - 1e-7 <= y <= max(y0, y1) + 1e-7:
            return boundary
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


def interior_point(points):
    """A point strictly inside the polygon: the centroid of its largest convex piece."""
    pieces = trapezoids(points)
    if not pieces:
        return None
    q = max(pieces, key=lambda piece: abs(area(piece)))
    return [sum(p[0] for p in q) / len(q), sum(p[1] for p in q) / len(q)]


def _bbox(points):
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _touch(b1, b2, tol=1e-7):
    return b1[0] <= b2[2] + tol and b2[0] <= b1[2] + tol and b1[1] <= b2[3] + tol and b2[1] <= b1[3] + tol


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def root(self, i):
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def join(self, i, j):
        self.p[self.root(i)] = self.root(j)


def _pairs(boxes, size=50.0):
    grid = {}
    for i, b in enumerate(boxes):
        for gx in range(int(math.floor(b[0] / size)), int(math.floor(b[2] / size)) + 1):
            for gy in range(int(math.floor(b[1] / size)), int(math.floor(b[3] / size)) + 1):
                grid.setdefault((gx, gy), []).append(i)
    pairs = set()
    for items in grid.values():
        for x in range(len(items)):
            for y in range(x + 1, len(items)):
                pairs.add((min(items[x], items[y]), max(items[x], items[y])))
    return sorted(pairs)


def exact_components(metals, cuts):
    """``metals`` [(layer, points)], ``cuts`` [(lower, upper, points)] on the integer nm grid -> (component id per
    metal, dangling cuts).  Same rule as :func:`shapely_components`: shared area > AREA_MIN or a shared edge of at
    least EDGE_MIN."""
    uf = _UF(len(metals))
    boxes = [_bbox(p) for _l, p in metals]
    pieces = [trapezoids(p) for _l, p in metals]
    for i, j in _pairs(boxes, 50000.0):
        if metals[i][0] != metals[j][0] or not _touch(boxes[i], boxes[j]) or uf.root(i) == uf.root(j):
            continue
        if overlap_area(None, None, pieces[i], pieces[j]) > AREA_MIN or edge_contact(metals[i][1], metals[j][1]) >= EDGE_MIN:
            uf.join(i, j)
    return _join_cuts(uf, metals, boxes, cuts, lambda i, cut, cut_pieces: overlap_area(None, None, pieces[i], cut_pieces))


def _join_cuts(uf, metals, boxes, cuts, shared):
    """Join conductors through via cuts.  One physical cut may be listed for several (lower, upper) rules (e.g. a contact cut:
    PO-M1, psub-M1, nsub-M1); every applicable rule is evaluated and the cut is dangling only when none of them
    connects both of its layers."""
    by_layer = {}
    for i, (layer, _p) in enumerate(metals):
        by_layer.setdefault(layer, []).append(i)
    # Grouped by cut LAYER first, then by physical shape: coincident shapes on different cut layers
    # are separate cuts; one cut layer's shape is evaluated under every rule of that layer.
    physical = {}
    for cut in cuts:
        lower, upper, points = cut[0], cut[1], cut[2]
        layer = cut[3] if len(cut) > 3 else (lower, upper)
        key = (layer, tuple(map(tuple, points)))
        entry = physical.setdefault(key, dict(points=points, rules=[], layer=layer))
        if (lower, upper) not in entry['rules']:
            entry['rules'].append((lower, upper))
    dangling = []
    for entry in physical.values():
        points = entry['points']
        cb = _bbox(points)
        cp = trapezoids(points)
        connected, tried = False, []
        for lower, upper in entry['rules']:
            hit = {}
            for side in (lower, upper):
                hit[side] = [i for i in by_layer.get(side, []) if _touch(boxes[i], cb, 0.0) and shared(i, points, cp) > AREA_MIN]
            tried.append(dict(lower=lower, upper=upper, lower_hits=len(hit[lower]), upper_hits=len(hit[upper])))
            if hit[lower] and hit[upper]:
                connected = True
                group = hit[lower] + hit[upper]
                for i in group[1:]:
                    uf.join(i, group[0])
        if not connected:
            dangling.append(dict(at=[round((cb[0] + cb[2]) / 2 / SCALE, 4), round((cb[1] + cb[3]) / 2 / SCALE, 4)],
                                 cut_layer=list(entry['layer']) if isinstance(entry['layer'], tuple) else entry['layer'], rules=tried, lower=tried[0]['lower'], upper=tried[0]['upper'],
                                 lower_hits=tried[0]['lower_hits'], upper_hits=tried[0]['upper_hits']))
    return [uf.root(i) for i in range(len(metals))], dangling


def shapely_components(metals, cuts):
    """Same contract and rule as exact_components with shapely areas (integer nm coordinates); the shared-edge
    length uses the same exact collinear test (one definition for both engines)."""
    from shapely.geometry import Polygon
    from shapely.strtree import STRtree
    shapes = [Polygon(p).buffer(0) for _l, p in metals]
    boxes = [_bbox(p) for _l, p in metals]
    uf = _UF(len(metals))
    tree = STRtree(shapes)
    for i, shape in enumerate(shapes):
        for j in tree.query(shape):
            j = int(j)
            if j <= i or metals[i][0] != metals[j][0] or uf.root(i) == uf.root(j):
                continue
            if shape.intersection(shapes[j]).area > AREA_MIN or edge_contact(metals[i][1], metals[j][1]) >= EDGE_MIN:
                uf.join(i, j)
    return _join_cuts(uf, metals, boxes, cuts, lambda i, cut, _pieces: shapes[i].intersection(Polygon(cut)).area)


def engine():
    try:
        import shapely  # noqa: F401
        return 'shapely'
    except ImportError:
        return 'flux-exact'


# ----------------------------------------------------------------------------------------------------- report
def _locate_all(point, layer, metals, comp, boundary=True):
    """Every component whose conductor on ``layer`` contains ``point`` (independent of shape order)."""
    out = set()
    for i, (l, p) in enumerate(metals):
        if l == layer and point_in(point, p, boundary=boundary):
            out.add(comp[i])
    return out


def _nm(points):
    return [(int(round(float(x) * SCALE)), int(round(float(y) * SCALE))) for x, y in points]


def evaluate(metals, cuts, labels, expected, method=None, extra_problems=()):
    """``metals``/``cuts`` real conductors (um), ``labels`` [(text, metal layer, [x, y])], ``expected`` from
    :func:`expectation`.  Returns the report (``ok``, ``problems``, ``warnings``, per-net components ...).

    Rules: every winding one component; two different nets on one component is a short unless both
    are in one declared ``shared`` group (local returns); every component belongs to a declared net; every label sits
    on conductors of exactly one net that declares that pin (several nets under the point: ambiguous); every
    declared pin is labelled on its net; no via cut dangles.  All on the integer nm grid."""
    method = method or engine()
    metals = [(layer, _nm(p)) for layer, p in metals]
    cuts = [(c[0], c[1], _nm(c[2])) + tuple(c[3:]) for c in cuts]
    comp, dangling = (shapely_components if method == 'shapely' else exact_components)(metals, cuts)
    windings = set(expected['windings'])
    nets, problems, warnings = {}, list(extra_problems), []
    shared = []
    known = set(expected.get('known_nets') or expected['nets'])
    signal = set(expected.get('signal_nets') or [])
    for group in expected.get('shared') or []:
        # Re-checked here too (a spec read back from a job file): lists of >= 2 known ground net names, no winding, no
        # driven port.
        valid = isinstance(group, list) and all(isinstance(n, str) for n in group) and len(set(group)) >= 2
        if not valid or set(group) & windings or not set(group) <= known or set(group) & signal:
            problems.append('invalid shared ground conductor group %r (known ground nets only: no winding, no driven port)'
                            % (group,))
        else:
            shared.append(set(group))
    owners = {}
    for net, samples in expected['nets'].items():
        found, missing = set(), []
        for layer, point in samples:
            at = (float(point[0]) * SCALE, float(point[1]) * SCALE)
            hit = _locate_all(at, layer, metals, comp, boundary=False) or _locate_all(at, layer, metals, comp)
            if not hit:
                missing.append(dict(layer=layer, at=[round(float(v), 4) for v in point]))
            for c in hit:
                found.add(c)
                owners.setdefault(c, set()).add(net)
        nets[net] = dict(components=len(found), winding=net in windings, missing_shapes=missing[:5], missing_count=len(missing))
        nets[net]['_ids'] = found
        if net in windings and len(found) != 1:
            problems.append('winding %s has %d connected components of real metal (one required)' % (net, len(found)))
        if missing:
            problems.append('net %s: %d Flux shapes have no real conductor under them' % (net, len(missing)))
    shorts = set()
    for c, owner in owners.items():
        if len(owner) < 2:
            continue
        if any(owner <= group for group in shared):
            i = next(k for k in range(len(metals)) if comp[k] == c)
            b = _bbox(metals[i][1])
            warnings.append('declared shared ground conductor: %s are one conductor (%s at [%.3f, %.3f])' % (
                ' + '.join(sorted(owner)), metals[i][0], (b[0] + b[2]) / 2 / SCALE, (b[1] + b[3]) / 2 / SCALE))
        else:
            shorts.add(tuple(sorted(owner)))
    for owner in sorted(shorts):
        problems.append('short: %s are one conductor' % ' + '.join(owner))
    stray = sorted({comp[i] for i in range(len(metals))} - set(owners))
    if stray:
        where = []
        for c in stray[:5]:
            i = next(k for k in range(len(metals)) if comp[k] == c)
            b = _bbox(metals[i][1])
            where.append('%s at [%.3f, %.3f]' % (metals[i][0], (b[0] + b[2]) / 2 / SCALE, (b[1] + b[3]) / 2 / SCALE))
        problems.append('%d conductor component(s) belong to no winding or declared ground/context: %s'
                        % (len(stray), '; '.join(where)))
    declared = {}
    for pin in expected['pins']:
        declared.setdefault(pin['name'], set()).add(pin['net'])
    seen = {}
    for text, layer, at in labels:
        if text not in declared:
            continue
        point = (float(at[0]) * SCALE, float(at[1]) * SCALE)
        hits = _locate_all(point, layer, metals, comp)
        under = set().union(*(owners.get(c, set()) for c in hits)) if hits else set()
        # Several conductors under the point (a common corner) that belong to different nets: ambiguous.  One
        # conductor (also one shared by a declared group) or several of one net is fine.
        if len(hits) > 1 and len({frozenset(owners.get(c, set())) for c in hits}) > 1:
            problems.append('label %s (%s) at [%.3f, %.3f]: pin position ambiguous, conductors of %s meet there'
                            % (text, layer, at[0], at[1], ' / '.join(sorted(under))))
            continue
        on = under & declared[text]
        if not on:
            problems.append('label %s (%s) at [%.3f, %.3f] is not on a conductor of %s'
                            % (text, layer, at[0], at[1], ' / '.join(sorted(declared[text]))))
            continue
        for c in hits:
            seen.setdefault(text, {}).setdefault(c, set()).update(on)
    pins = []
    for pin in expected['pins']:
        hits = [c for c, on in seen.get(pin['name'], {}).items() if pin['net'] in on]
        ok = bool(hits) and (pin['net'] not in windings or nets[pin['net']]['components'] == 1)
        pins.append(dict(name=pin['name'], net=pin['net'], layer=pin['layer'], on_net=ok))
        if not hits:
            problems.append('pin %s of net %s has no label on its conductor' % (pin['name'], pin['net']))
    for name, where in seen.items():
        if len(where) > 1:
            warnings.append('pin %s labels %d separate conductors (%s)' % (name, len(where), ' / '.join(
                sorted({n for on in where.values() for n in on}))))
    if dangling:
        problems.append('%d via cut(s) without conductor overlap on both layers' % len(dangling))
    for value in nets.values():
        value.pop('_ids', None)
    return dict(ok=not problems, method=method, nets=nets, windings=sorted(windings), pins=pins,
                dangling_vias=dangling[:20], dangling_count=len(dangling), problems=problems, warnings=sorted(set(warnings)),
                conductor_shapes=len(metals), via_cuts=len(cuts), components=len(set(comp)),
                rules=dict(grid_nm=1, area_min_nm2=AREA_MIN, edge_min_nm=EDGE_MIN))


def expectation(geometry):
    """What the real conductors must show, from the Flux geometry: interior points per net, the winding nets
    (every net with a shape outside PGS / ring / ground route), pins (name, net, layer, rectangle centre)."""
    nets, kinds = {}, {}
    for poly in geometry.get('polygons', []):
        point = interior_point(poly['points'])
        if point is not None:
            nets.setdefault(poly['net'], []).append((poly['layer'], point))
        kinds.setdefault(poly['net'], set()).add(poly.get('part'))
    for via in geometry.get('vias', []):
        for side in ('lower', 'upper'):
            (x0, y0), (x1, y1) = via_box(via, side)
            nets.setdefault(via['net'], []).append((via[side], [(x0 + x1) / 2, (y0 + y1) / 2]))
    windings = sorted(net for net, parts in kinds.items() if parts - set(GROUND_PARTS))
    pins = []
    for p in geometry.get('ports', []):
        if not p.get('net') or p.get('net') not in nets:
            continue
        (x0, y0), (x1, y1) = p['bbox']
        pins.append(dict(name=p['name'], net=p['net'], layer=p['layer'], point=[(x0 + x1) / 2, (y0 + y1) / 2]))
    return dict(nets=nets, windings=windings, pins=pins, shared=[], signal_nets=expectation_signal_nets(geometry))


def normalize_shared(groups):
    """The one structural check and canonical form of a shared-ground declaration, used by the assembly,
    the interface write-back and the interface EM status check: a list of lists of non-empty strings; each group deduplicated, sorted, at
    least two distinct names; groups sorted and deduplicated.  Anything else raises ValueError."""
    if groups is None:
        return []
    if not isinstance(groups, list):
        raise ValueError('shared ground conductors must be a list of net-name lists')
    out = set()
    for group in groups:
        if not isinstance(group, list) or not all(isinstance(n, str) and n for n in group):
            raise ValueError('shared ground conductor group %r must be a list of net names' % (group,))
        names = tuple(sorted(set(group)))
        if len(names) < 2:
            raise ValueError('shared ground conductor group %r needs at least two distinct nets' % (group,))
        out.add(names)
    return [list(g) for g in sorted(out)]


def validate_shared(groups, geometry):
    """Strictly checked groups of GROUND nets allowed to be one conductor.

    A group is a list of at least two distinct known net names.  Refused: anything else (a string, a dict, nested
    lists ...), a winding net (any shape outside PGS / ring / ground route) and a net carrying a driven (signal) EM
    port (e.g. PGS_GND with pgs_ground 'port').  Returns the sorted groups.  Callers take ``groups`` only from the
    assembly declaration (``options.shared_ground_conductors``), never from a job config or a result field."""
    groups = normalize_shared(groups)
    if not groups:
        return []
    kinds = {}
    for poly in geometry.get('polygons', []):
        kinds.setdefault(poly['net'], set()).add(poly.get('part'))
    signal = set(expectation_signal_nets(geometry))
    out = []
    for group in groups:
        unknown = [n for n in group if n not in kinds]
        if unknown:
            raise ValueError('shared ground conductor group names unknown nets %s' % ', '.join(unknown))
        windings = [n for n in group if kinds[n] - set(GROUND_PARTS)]
        if windings:
            raise ValueError('shared ground conductor group names winding nets %s; only ground nets may share' % ', '.join(windings))
        driven = [n for n in group if n in signal]
        if driven:
            raise ValueError('shared ground conductor group names nets with driven EM ports %s' % ', '.join(driven))
        out.append(sorted(set(group)))
    return sorted(out)


def expectation_signal_nets(geometry):
    """Nets carrying a driven port (kind signal / tap; without a kind: role signal / tap)."""
    return sorted({p['net'] for p in geometry.get('ports', []) if p.get('net') and
                   (p.get('kind') in ('signal', 'tap') or (p.get('kind') is None and p.get('role', 'signal') in ('signal', 'tap')))})


def via_box(via, side):
    """Metal of a native via array on ``side`` (cut array + that side's enclosure), [[x0, y0], [x1, y1]]."""
    cx, cy = (float(v) for v in via['cut_size'])
    sx, sy = (float(v) for v in via['cut_spacing'])
    enclosure = (via.get('enclosures') or {}).get(side) or via[side + '_enclosure']
    w = via['columns'] * cx + (via['columns'] - 1) * sx
    h = via['rows'] * cy + (via['rows'] - 1) * sy
    ox, oy = (float(v) for v in via['origin'])
    return [[ox - w / 2 - float(enclosure[0]), oy - h / 2 - float(enclosure[1])],
            [ox + w / 2 + float(enclosure[0]), oy + h / 2 + float(enclosure[1])]]


def via_cuts(via):
    """The individual cut rectangles of a native via array."""
    cx, cy = (float(v) for v in via['cut_size'])
    sx, sy = (float(v) for v in via['cut_spacing'])
    ox, oy = (float(v) for v in via['origin'])
    px, py = cx + sx, cy + sy
    x0, y0 = ox - (via['columns'] - 1) * px / 2, oy - (via['rows'] - 1) * py / 2
    out = []
    for i in range(int(via['columns'])):
        for j in range(int(via['rows'])):
            x, y = x0 + i * px, y0 + j * py
            out.append([[x - cx / 2, y - cy / 2], [x + cx / 2, y - cy / 2], [x + cx / 2, y + cy / 2], [x - cx / 2, y + cy / 2]])
    return out


def _rect(box):
    (x0, y0), (x1, y1) = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def check_geometry(geometry, method='flux-exact', shared=None):
    """Connectivity of a Flux geometry dict: polygons + every native via as its real cut array with its own lower /
    upper enclosure metal (as the via cell streams it); pins at their rectangle centres."""
    metals = [(p['layer'], p['points']) for p in geometry.get('polygons', [])]
    cuts = []
    for via in geometry.get('vias', []):
        for side in ('lower', 'upper'):
            metals.append((via[side], _rect(via_box(via, side))))
        cuts.extend((via['lower'], via['upper'], c, via.get('cut_layer') or (via['lower'], via['upper'])) for c in via_cuts(via))
    expected = expectation(geometry)
    expected['shared'] = validate_shared(shared, geometry)
    expected['known_nets'] = sorted(expected['nets'])
    labels = [(p['name'], p['layer'], p['point']) for p in expected['pins']]
    return evaluate(metals, cuts, labels, expected, method)


# ------------------------------------------------------------------------------------------------- GDS reading
def _pin_name(value):
    """Terminal name of a native Cadence pin property 1 ("<access> <pin> <terminal> <direction>")."""
    parts = value.rstrip('\0').split()
    return parts[2] if len(parts) >= 3 else (parts[0] if parts else '')


def _real8(b):
    sign = -1 if b[0] & 0x80 else 1
    exponent = (b[0] & 0x7f) - 64
    mantissa = int.from_bytes(b[1:8], 'big') / float(1 << 56)
    return sign * mantissa * 16.0 ** exponent


def read_gds(path):
    """Flux's own GDS reader: {cell: dict(polys=[(l, dt, pts)], texts=[(l, dt, text, xy)], refs=[...])}, top, unit (um)."""
    data = Path(path).read_bytes()
    cells, cell, cur, unit, off = {}, None, None, 1e-3, 0
    while off + 4 <= len(data):
        size, kind, _dt = struct.unpack('>HBB', data[off:off + 4])
        if size < 4:
            break
        body = data[off + 4:off + size]
        off += size
        if kind == 3:
            unit = _real8(body[8:16]) * 1e6
        elif kind == 6:
            cell = dict(polys=[], texts=[], refs=[], paths=0)
            cells[body.rstrip(b'\0').decode('ascii')] = cell
        elif kind in (8, 9, 10, 11, 12, 45):
            cur = dict(kind=kind, strans=0, angle=0.0, mag=1.0)
            if kind == 9:
                cell['paths'] += 1
        elif cur is None:
            continue
        elif kind == 13:
            cur['layer'] = struct.unpack('>h', body)[0]
        elif kind in (14, 22):
            cur['dt'] = struct.unpack('>h', body)[0]
        elif kind == 16:
            vals = struct.unpack('>%di' % (len(body) // 4), body)
            cur['xy'] = [(vals[i] * unit, vals[i + 1] * unit) for i in range(0, len(vals), 2)]
        elif kind == 18:
            cur['sname'] = body.rstrip(b'\0').decode('ascii')
        elif kind == 19:
            cur['colrow'] = struct.unpack('>hh', body)
        elif kind == 25:
            cur['string'] = body.rstrip(b'\0').decode('ascii', 'replace')
        elif kind == 43:
            cur['propattr'] = struct.unpack('>h', body)[0]
        elif kind == 44 and cur.get('propattr') == 1:
            cur['pin'] = _pin_name(body.rstrip(b'\0').decode('ascii', 'replace'))
        elif kind == 26:
            cur['strans'] = struct.unpack('>H', body)[0]
        elif kind == 27:
            cur['mag'] = _real8(body)
        elif kind == 28:
            cur['angle'] = _real8(body)
        elif kind == 17:
            if cur['kind'] == 8:
                cell['polys'].append((cur['layer'], cur.get('dt', 0), cur['xy'][:-1]))
                if cur.get('pin'):
                    # Native pin (property 1 = terminal name, as Virtuoso streams pins): a label at its interior point.
                    at = interior_point(cur['xy'][:-1])
                    if at is not None:
                        cell['texts'].append((cur['layer'], cur.get('dt', 0), cur['pin'], tuple(at)))
            elif cur['kind'] == 12:
                cell['texts'].append((cur['layer'], cur.get('dt', 0), cur.get('string', ''), cur['xy'][0]))
            elif cur['kind'] in (10, 11):
                cell['refs'].append(cur)
            cur = None
    used = {r['sname'] for c in cells.values() for r in c['refs']}
    tops = [name for name in cells if name not in used]
    return cells, tops


def _apply(ref, point):
    x, y = point
    if ref['strans'] & 0x8000:
        y = -y
    m = ref.get('mag', 1.0)
    a = math.radians(ref.get('angle', 0.0))
    ca, sa = round(math.cos(a), 12), round(math.sin(a), 12)
    return (m * (x * ca - y * sa), m * (x * sa + y * ca))


def flatten_gds(path, top):
    """Flattened polygons [(l, dt, pts)] and labels [(l, dt, text, xy)] of cell ``top`` (exact reader)."""
    cells, _tops = read_gds(path)
    if top not in cells:
        raise ValueError('GDS has no cell %s' % top)
    polys, texts = [], []

    def walk(name, chain, depth):
        if depth > 32:
            raise ValueError('GDS hierarchy too deep')
        c = cells[name]
        if c['paths']:
            raise ValueError('GDS cell %s holds PATH records; the exact reader needs boundaries' % name)

        def tf(p):
            for ref, origin in reversed(chain):
                q = _apply(ref, p)
                p = (q[0] + origin[0], q[1] + origin[1])
            return p
        for l, dt, pts in c['polys']:
            polys.append((l, dt, [tf(p) for p in pts]))
        for l, dt, s, xy in c['texts']:
            texts.append((l, dt, s, tf(xy)))
        for ref in c['refs']:
            if ref['kind'] == 10:
                walk(ref['sname'], chain + [(ref, ref['xy'][0])], depth + 1)
            else:
                cols, rows = ref['colrow']
                (ox, oy), (cx, cy), (rx, ry) = ref['xy'][:3]
                for i in range(cols):
                    for j in range(rows):
                        origin = (ox + (cx - ox) * i / cols + (rx - ox) * j / rows, oy + (cy - oy) * i / cols + (ry - oy) * j / rows)
                        walk(ref['sname'], chain + [(ref, origin)], depth + 1)
    walk(top, [], 0)
    return polys, texts, top


def read_gds_gdstk(path, top=None):
    import gdstk
    lib = gdstk.read_gds(str(path))
    cells = {c.name: c for c in lib.cells}
    if top is None:
        raise ValueError('the top cell must be named (the cell the pin audit and EMX use)')
    if top not in cells:
        raise ValueError('GDS has no cell %s' % top)
    cell = cells[top]
    polys, texts = [], [(t.layer, t.texttype, t.text, tuple(t.origin)) for t in cell.get_labels()]
    for p in cell.get_polygons(include_paths=True):
        pts = [tuple(map(float, v)) for v in p.points]
        polys.append((p.layer, p.datatype, pts))
        value = _pin_name(p.get_gds_property(1) or '')
        if value:
            at = interior_point(pts)
            if at is not None:
                texts.append((p.layer, p.datatype, value, tuple(at)))
    return polys, texts, top


def check_gds(path, spec, method=None, top=None, process_file=None):
    """Connectivity of the streamed GDS cell ``top`` -- the same top cell the native pin audit and EMX use, given by
    the caller.  ``spec`` (from :func:`gds_spec`): expectation + conductor / cut / marker LPPs of the
    whole technology stack; a GDS layer outside all three is reported."""
    if not top:
        raise ValueError('check_gds needs the top cell name the pin audit and EMX use')
    if process_file is not None:
        # a replay must use the job's own proc; a spec without it, or with another one, is refused.
        if not spec.get('proc'):
            raise ValueError('connectivity spec has no proc entry; refusing to replay without the job process file')
        if str(Path(spec['proc'])) != str(Path(process_file)):
            raise ValueError('connectivity spec proc %s is not the job process file %s' % (spec['proc'], process_file))
    method = method or engine()
    reader = 'flux'
    if method == 'shapely':
        try:
            polys, texts, top = read_gds_gdstk(path, top)
            reader = 'gdstk'
        except ImportError:
            polys, texts, top = flatten_gds(path, top)
    else:
        polys, texts, top = flatten_gds(path, top)
    conductor = {tuple(lpp): name for name, lpps in spec['metals'].items() for lpp in lpps}
    proc_cuts = []
    if spec.get('proc') and Path(spec['proc']).is_file():
        # The job's proc is read again: a spec read back from a job file cannot drop a proc conductor or via.
        parsed = proc_stack(spec['proc'])
        alias = {}
        for pname, plpps in parsed['conductors'].items():
            for lpp in plpps:
                conductor.setdefault(tuple(lpp), 'proc:' + pname)
            alias[pname] = conductor[tuple(plpps[0])]
        for via in parsed['vias']:
            lower, upper = alias.get(via['lower']), alias.get(via['upper'])
            if lower and upper:
                proc_cuts += [dict(layer='proc', lpp=list(lpp), lower=lower, upper=upper) for lpp in via['cuts']]
    marker = {tuple(lpp): name for name, lpps in spec.get('pins', {}).items() for lpp in lpps}
    marker.update(conductor)                 # TEXT / property pins on a drawing LPP name that conductor too
    cut_of = {}
    for c in list(spec['cuts']) + proc_cuts:
        pair = (c['lower'], c['upper'])
        if pair not in cut_of.setdefault(tuple(c['lpp']), []):
            cut_of[tuple(c['lpp'])].append(pair)
    metals = [(conductor[(l, dt)], pts) for l, dt, pts in polys if (l, dt) in conductor and len(pts) >= 3]
    cuts = [(lower, upper, pts, (l, dt)) for l, dt, pts in polys if (l, dt) in cut_of for lower, upper in cut_of[(l, dt)]]
    labels = [(s_, marker[(l, dt)], xy) for l, dt, s_, xy in texts if (l, dt) in marker]
    other = sorted({(l, dt) for l, dt, _p in polys if (l, dt) not in conductor and (l, dt) not in cut_of and (l, dt) not in marker} |
                   {(l, dt) for l, dt, _s, _xy in texts if (l, dt) not in conductor and (l, dt) not in cut_of and (l, dt) not in marker})
    mapped = {tuple(v) for v in spec.get('mapped_lpps') or []}
    # an LPP of the stream map that is no conductor / via / pin / label (boundary, text ...)
    # is non-electrical: ignored and listed.  Only an LPP the map does not know at all is an error.
    ignored = [k for k in other if k in mapped]
    unknown = [k for k in other if k not in mapped]
    extra = ['GDS layers not in the stream map: %s' % ', '.join('%d/%d' % k for k in unknown)] if unknown else []
    expected = dict(spec['expected'], pins=[dict(p, point=None) for p in spec['expected']['pins']])
    report = evaluate(metals, cuts, labels, expected, method, extra_problems=extra)
    if ignored:
        report['warnings'] = sorted(set(report['warnings']) | {'non-electrical LPPs ignored: %s' % ', '.join(
            '%d/%d (%s)' % (k[0], k[1], spec.get('lpp_names', {}).get('%d/%d' % k, '?')) for k in ignored)})
    report.update(source='gds', gds=str(path), top=top, reader=reader, unknown_lpps=[list(k) for k in unknown],
                  ignored_lpps=[list(k) for k in ignored],
                  conductor_lpps={k: v for k, v in spec['metals'].items()}, stack_source=spec.get('stack_source'))
    return report


def conductor_stack(technology):
    """The technology's conductor stack: metal layer names and via (cut, lower, upper) -- what EMX solves."""
    metals = [layer['name'] for layer in technology.get('layers', [])]
    vias = [dict(cut=v['cut_layer'], lower=v['lower'], upper=v['upper']) for v in technology.get('vias', []) if v.get('cut_layer')]
    return dict(metals=metals, vias=vias)


def proc_stack(path):
    """Conductors and vias of an EMX .proc file: ``define NAME = EXPR`` (GDS layers as ``L<l>T<dt>``),
    ``conductor ... NAME`` and ``via LOWER UPPER R ohms/via EXPR``.  A conductor is every LPP its define names (an
    AND / count() expression is taken as the union of its layers: conservative, a shape on any of them conducts);
    a via's cut LPPs are those of its expression's defines other than LOWER / UPPER.
    Returns dict(conductors={name: [[l, dt], ...]}, vias=[dict(lower, upper, cuts=[[l, dt], ...])])."""
    import re
    text = Path(path).read_text(errors='replace')
    defines, conductors, vias = {}, {}, []

    def lpps(expr, seen=()):
        found = [[int(l), int(d)] for l, d in re.findall(r'L(\d+)T(\d+)', expr)]
        for word in re.findall(r'[A-Za-z_][A-Za-z_0-9]*', expr):
            if word in defines and word not in seen:
                found += lpps(defines[word], seen + (word,))
        return sorted({tuple(v) for v in found})
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        m = re.match(r'define\s+([A-Za-z_][A-Za-z_0-9]*)\s*=\s*(.+)$', line)
        if m:
            defines[m.group(1)] = m.group(2).strip()
            continue
        words = line.split()
        if words[0] == 'conductor' and len(words) >= 3:
            name = words[-1]
            found = lpps(defines.get(name, name))
            if found:
                conductors[name] = [list(v) for v in found]
        elif words[0] == 'via' and len(words) >= 4:
            lower, upper, expr = words[1], words[2], words[-1]
            names = [w for w in re.findall(r'[A-Za-z_][A-Za-z_0-9]*', expr) if w not in (lower, upper, 'count')]
            cuts = sorted({tuple(v) for w in names for v in lpps(defines.get(w, w))} |
                          {tuple(map(int, v)) for v in re.findall(r'L(\d+)T(\d+)', expr)})
            if cuts:
                vias.append(dict(lower=lower, upper=upper, cuts=[list(v) for v in cuts]))
    return dict(conductors=conductors, vias=vias)


def gds_spec(geometry, mapping, stack=None, shared=None, proc=None):
    """Inputs for :func:`check_gds` from the Flux geometry, the native stream map ``{(layer, purpose): (l, dt)}``, the
    technology's conductor ``stack`` (:func:`conductor_stack`) and the job's EMX ``proc`` file.

    Conductors are the union of the stack's metals (their ``drawing`` LPP) and every conductor the proc defines
    (e.g. poly joined to M1 by a contact); a proc conductor on a stack metal's LPP is that
    metal.  Vias likewise.  Every LPP whose purpose is a pin or a label only carries pin names.  Without stack and
    proc the layers of the geometry are used (``stack_source``).  ``shared``: see :func:`validate_shared`."""
    expected = expectation(geometry)
    expected['shared'] = validate_shared(shared, geometry)
    sources = []
    names, vias = [], []
    if stack:
        names = list(stack['metals'])
        vias = [(v['cut'], v['lower'], v['upper']) for v in stack['vias']]
        sources.append('technology')
    if not stack and not proc:
        names = sorted({p['layer'] for p in geometry.get('polygons', [])} | {p['layer'] for p in geometry.get('ports', [])} |
                       {via[side] for via in geometry.get('vias', []) for side in ('lower', 'upper')})
        vias = sorted({(via['cut_layer'], via['lower'], via['upper']) for via in geometry.get('vias', []) if via.get('cut_layer')})
        sources.append('geometry')
    metals, pins = {}, {}
    for name in names:
        if (name, 'drawing') in mapping:
            metals[name] = [list(mapping[(name, 'drawing')])]
        marks = [list(v) for (layer, purpose), v in sorted(mapping.items())
                 if layer == name and ('pin' in purpose.lower() or 'label' in purpose.lower()) and v != mapping.get((name, 'drawing'))]
        if marks:
            pins[name] = marks
    cuts = []
    for cut, lower, upper in vias:
        if (cut, 'drawing') in mapping:
            cuts.append(dict(layer=cut, lpp=list(mapping[(cut, 'drawing')]), lower=lower, upper=upper))
        marks = [list(v) for (layer, purpose), v in sorted(mapping.items())
                 if layer == cut and ('pin' in purpose.lower() or 'label' in purpose.lower())]
        if marks:
            pins.setdefault(cut, []).extend(marks)
    if proc:
        parsed = proc_stack(proc)
        by_lpp = {tuple(v[0]): k for k, v in metals.items()}
        alias = {}
        for pname, plpps in parsed['conductors'].items():
            known = [by_lpp[tuple(v)] for v in plpps if tuple(v) in by_lpp]
            if known:
                alias[pname] = known[0]
                extra = [v for v in plpps if tuple(v) not in by_lpp]
                if extra:
                    metals[known[0]] = metals[known[0]] + extra
            else:
                alias[pname] = 'proc:' + pname
                metals['proc:' + pname] = [list(v) for v in plpps]
        have = {(tuple(c['lpp']), c['lower'], c['upper']) for c in cuts}
        for via in parsed['vias']:
            lower, upper = alias.get(via['lower']), alias.get(via['upper'])
            if not lower or not upper:
                continue
            for lpp in via['cuts']:
                if (tuple(lpp), lower, upper) not in have:
                    cuts.append(dict(layer='proc:' + via['lower'] + '-' + via['upper'], lpp=list(lpp), lower=lower, upper=upper))
                    have.add((tuple(lpp), lower, upper))
        sources.append('proc')
    return dict(expected=dict(nets={k: [[l, list(p)] for l, p in v] for k, v in expected['nets'].items()},
                              windings=expected['windings'], shared=expected['shared'],
                              known_nets=sorted(expected['nets']), signal_nets=expected['signal_nets'],
                              pins=[{k: v for k, v in p.items() if k != 'point'} for p in expected['pins']]),
                metals=metals, pins=pins, cuts=cuts, stack_source='+'.join(sources),
                proc=str(proc) if proc else None,
                mapped_lpps=sorted({tuple(v) for v in mapping.values()}),
                lpp_names={'%d/%d' % tuple(v): '%s %s' % k for k, v in sorted(mapping.items())})


def main(argv=None):
    """``python magconn.py LAYOUT.gds JOB.json [--method flux-exact|shapely]``: check a streamed GDS against the
    connectivity spec an EMX job of an assembly carries (``connectivity_spec``)."""
    import argparse
    import json
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('gds')
    parser.add_argument('job')
    parser.add_argument('--method', choices=('flux-exact', 'shapely'))
    args = parser.parse_args(argv)
    job = json.loads(Path(args.job).read_text())
    spec = job.get('connectivity_spec')
    if not spec:
        parser.error('the job has no connectivity_spec (not an assembly job)')
    report = check_gds(args.gds, spec, args.method, top=job['source']['cell'],
                       process_file=job['inputs']['process_file']['path'])
    print(json.dumps(report, indent=1))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
