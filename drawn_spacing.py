"""Space check on the drawn metal, the way a design-rule check does it: on the merged outline of each layer.

``geometry.validate_geometry`` compares polygons pair by pair.  That reports strips that a join covers, and it does not
see a notch or an acute wedge between two polygons of one net that touch.  Here every outline edge is first cut down to
the parts that really border on empty space; two such parts that face each other must keep the spacing.
"""
import math

import geometry as common

PROBE = 1e-4        # um beside an edge where it is tested for metal
OPEN = -1e-6        # facing edges: angle below 90 degrees


def _inside(x, y, poly):
    hit = False
    ax, ay = poly[-1]
    for bx, by in poly:
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            hit = not hit
        ax, ay = bx, by
    return hit


def _area(poly):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))


def outline(polygons, near=None):
    """Edges of the union of ``polygons`` [(points, tag)]: [(a, b, outward normal, tag)], only within the box ``near``."""
    shapes = [(points, tag, common._bbox(points)) for points, tag in polygons]
    if near is not None:
        shapes = [item for item in shapes if not (item[2][0] > near[2] or item[2][2] < near[0] or item[2][1] > near[3] or item[2][3] < near[1])]
    out = []
    for index, (points, tag, box) in enumerate(shapes):
        touching = [(q, [(c, d, min(c[0], d[0]), min(c[1], d[1]), max(c[0], d[0]), max(c[1], d[1])) for c, d in zip(q, q[1:] + q[:1])])
                    for k, (q, unused, b) in enumerate(shapes)
                    if k != index and b[0] <= box[2] + PROBE and box[0] <= b[2] + PROBE and b[1] <= box[3] + PROBE and box[1] <= b[3] + PROBE]
        turn = 1.0 if _area(points) > 0 else -1.0
        for a, b in zip(points, points[1:] + points[:1]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(dx, dy)
            if length < 1e-9:
                continue
            x0, y0, x1, y1 = min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])
            if near is not None and (x0 > near[2] or x1 < near[0] or y0 > near[3] or y1 < near[1]):
                continue
            ux, uy = dx / length, dy / length
            nx, ny = uy * turn, -ux * turn
            cuts, covers = [0.0, length], []
            for q, edges in touching:
                found = False
                for c, d, cx0, cy0, cx1, cy1 in edges:
                    if cx0 > x1 + PROBE or cx1 < x0 - PROBE or cy0 > y1 + PROBE or cy1 < y0 - PROBE:
                        continue
                    sc, sd = (c[0] - a[0]) * nx + (c[1] - a[1]) * ny, (d[0] - a[0]) * nx + (d[1] - a[1]) * ny
                    tc, td = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy, (d[0] - a[0]) * ux + (d[1] - a[1]) * uy
                    # The cover is asked just outside the edge, so the crossings are taken there too.
                    if (sc > PROBE) != (sd > PROBE):
                        cuts.append(tc + (td - tc) * (PROBE - sc) / (sd - sc))
                        found = True
                if found or _inside(a[0] + nx * PROBE + ux * length / 2, a[1] + ny * PROBE + uy * length / 2, q):
                    covers.append(q)
            cuts = sorted(t for t in cuts if -1e-9 <= t <= length + 1e-9)
            start = None
            for t, following in zip(cuts, cuts[1:]):
                if following - t < 1e-9:
                    continue
                m = (t + following) / 2
                x, y = a[0] + ux * m + nx * PROBE, a[1] + uy * m + ny * PROBE
                if any(_inside(x, y, q) for q in covers):
                    if start is not None:
                        out.append(((a[0] + ux * start, a[1] + uy * start), (a[0] + ux * t, a[1] + uy * t), (nx, ny), tag))
                        start = None
                elif start is None:
                    start = t
            if start is not None:
                out.append(((a[0] + ux * start, a[1] + uy * start), (b[0], b[1]), (nx, ny), tag))
    return [item for item in out if math.hypot(item[1][0] - item[0][0], item[1][1] - item[0][1]) > 2.5 * PROBE]


def _outer_part(edge, a, n):
    """The part of ``edge`` on the outer side of the line through ``a`` with outward normal ``n``."""
    p, q = edge[0], edge[1]
    sp, sq = (p[0] - a[0]) * n[0] + (p[1] - a[1]) * n[1], (q[0] - a[0]) * n[0] + (q[1] - a[1]) * n[1]
    low = 1e-7
    if sp <= low and sq <= low:
        return None
    if sp >= 0 and sq >= 0:
        return p, q
    t = sp / (sp - sq)
    cut = (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)
    return (p, cut) if sp > 0 else (cut, q)


def close_edges(edges, need):
    """[(distance, point, tag, tag, edge, edge)] of facing outline edges closer than ``need``; point: beside the closest place."""
    out = []
    boxes = [(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])) for a, b, unused, tag in edges]
    order = sorted(range(len(edges)), key=lambda i: boxes[i][0])
    for place, i in enumerate(order):
        a, b, n, tag = edges[i]
        bi = boxes[i]
        for j in order[place + 1:]:
            bj = boxes[j]
            if bj[0] - bi[2] >= need:
                break
            if bj[1] - bi[3] >= need or bi[1] - bj[3] >= need:
                continue
            c, d, m, other = edges[j]
            if n[0] * m[0] + n[1] * m[1] > OPEN:
                continue
            first = _outer_part(edges[i], c, m)
            second = _outer_part(edges[j], a, n)
            if first is None or second is None:
                continue
            distance = min(common._point_segment_distance(first[0], *second), common._point_segment_distance(first[1], *second),
                           common._point_segment_distance(second[0], *first), common._point_segment_distance(second[1], *first))
            if distance < need:
                ends = [(common._point_segment_distance(end, *line), end) for line, pair in ((second, first), (first, second))
                        for end in pair]
                out.append((distance, tuple(round(value, 3) for value in min(ends)[1]), tag, other, first, second))
    return out


def violations(polygons, required, layers=None, near=None, tolerance=0.0):
    """{layer: [(distance, point, net, net, edge, edge)]}, closest first: metal closer than ``required(layer, width)`` allows."""
    by = {}
    for poly in polygons:
        if poly.get('points') and (layers is None or poly['layer'] in layers):
            by.setdefault(poly['layer'], []).append(poly)
    out = {}
    for layer, items in by.items():
        need = required(layer, max(float(poly.get('width') or 0.0) for poly in items)) - tolerance
        box = None if near is None else [near[0] - need, near[1] - need, near[2] + need, near[3] + need]
        found = close_edges(outline([(poly['points'], poly.get('net')) for poly in items], box), need)
        if found:
            out[layer] = sorted(found, key=lambda item: item[:2])
    return out


def filler(first, second, need, grid):
    """Polygon that closes the slot between two facing edges of one net where it is narrower than ``need``, or None.

    One edge must be horizontal or vertical, the other parallel to it or at 45 degrees: the slot is filled straight
    across from the first edge, up to the place where it is wide enough or where one of the edges ends.
    """
    for line, other in ((first, second), (second, first)):
        axis = 0 if abs(line[0][0] - line[1][0]) < 1e-9 else 1 if abs(line[0][1] - line[1][1]) < 1e-9 else None
        if axis is not None:
            break
    else:
        return None
    level, along = line[0][axis], 1 - axis
    low, high = max(min(p[along] for p in line), min(p[along] for p in other)), min(max(p[along] for p in line), max(p[along] for p in other))
    if high - low < grid / 2:
        return None
    a, b = sorted(other, key=lambda p: p[along])
    slope = (b[axis] - a[axis]) / (b[along] - a[along]) if b[along] - a[along] > 1e-9 else 0.0
    at = lambda value: a[axis] + slope * (value - a[along])
    if slope:
        wide = math.ceil(math.sqrt(2) * need / grid + 1) * grid
        reach = max(0.0, (wide - min(abs(at(low) - level), abs(at(high) - level))) / abs(slope))
        if abs(at(low) - level) < abs(at(high) - level):
            high = min(high, low + reach)
        else:
            low = max(low, high - reach)
    points = [(level, low), (at(low), low), (at(high), high), (level, high)]
    out = []
    for across, value in points:
        point = [round(round(v / grid) * grid, 9) for v in ((across, value) if axis == 0 else (value, across))]
        if point not in out:
            out.append(point)
    return out if len(out) > 2 else None
