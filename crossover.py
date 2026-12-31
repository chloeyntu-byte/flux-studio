"""Crossover (X) planning shared by every coil with an underpass: folded bridges, landing sites, wide pads.

What it solves
--------------
Two concentric rings of one winding are joined by an X on a symmetry axis: one bridge on the body metal, its
mirror image on the crossing metal with a native via landing at each end.  A small inner ring, a large gap or a
via landing wider than the wire leave no room for that on the straight edge at the axis.  Here the crossing
metal simply keeps following the ring's own centreline -- past the corner, down the next edge -- and lands
where there is room (it replaces the body metal there, so it needs no area of its own); the 45-degree part may
slide until it is collinear with the inner ring's 45-degree edge; a pad may be wider than the wire, off its
centre towards the free side, or shorter than the wire is wide.

Local frame
-----------
Everything is planned as an X at the *top*: the axis is x = 0, y points outwards, and a ring is described by
its half on the +x side as a polyline that starts on the axis (``Ring``; octagon and square have constructors,
any octilinear polyline works).  Positions on a ring are arc lengths ``t`` from the axis along that polyline.
``Frame('top'|'bottom'|'left'|'right', mirror)`` maps local points to the drawing and back.  In local
coordinates the underpass always runs from the outer ring at +x to the inner ring at -x and the body bridge is
its mirror image; ``mirror=-1`` swaps the two, which is how a caller balances underpasses between two arms.

Use
---
    rings  = {1: Ring.octagon(r1, w, grid), 2: ..., 3: ...}          # every ring that passes the window
    pads   = Pads(builder, body, crossing, w)                         # landings of the native via stack
    plan   = plan_window(rings, [Cross('L', 1, 3, w, pads)],          # X from ring 1 to ring 3
                         hops=[Hop('M', 2, Pads(builder, body, tap, w))],     # ring 2 jumps over it on TAP
                         spacing={body: s1, crossing: s2, tap: s3}, frame=Frame('top', mirror),
                         obstacles=[box_shape([tap], [x0, y0, x1, y1], s3)])
    if not plan.ok: plan.short, plan.where -> how many um are missing, and at which landing
    x = plan.crosses['L']
    builder.add_path(x.under, w, crossing, ..., whole=True); builder.add_path(x.over, w, body, ..., whole=True)
    x.outer.draw(builder, 'crossing', net); x.inner.draw(builder, 'crossing', net)
    plan.arc(1, +1, to=other_t)                                       # the ring that is left on the body metal

(``whole=True``: a wire may end shortly after a turn; it stays one polygon instead of being split into strips.)

``docs/CROSSOVERS.md`` has complete examples (a nested 2:1 window, two overlapping X, side axes).

A plan is decided on a handful of candidate diagonals; a landing is found by marching along the ring by the
measured clearance deficit, so one window costs milliseconds and nothing is drawn.  ``validate_geometry``
still has the last word on the drawn shapes.

The planner never replaces a construction that already works: generators keep their straight-edge formula and
ask for a plan only when it does not fit.
"""
import math

import geometry as common

ROOT2 = math.sqrt(2)
TAN = ROOT2 - 1
EPS = 1e-7


def _r(value):
    return round(value, 9)


def _mirror(points):
    return [[-x if x else 0.0, y] for x, y in points]


def _length(points):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:]))


def _clean(points):
    out = []
    for x, y in points:
        point = [_r(x), _r(y)]
        if out and abs(point[0] - out[-1][0]) < 1e-9 and abs(point[1] - out[-1][1]) < 1e-9:
            continue
        if len(out) > 1:
            a, b = out[-2], out[-1]
            u, v = (b[0] - a[0], b[1] - a[1]), (point[0] - b[0], point[1] - b[1])
            if abs(u[0] * v[1] - u[1] * v[0]) < 1e-9 and u[0] * v[0] + u[1] * v[1] > 0:
                out[-1] = point
                continue
        out.append(point)
    return out


# ------------------------------------------------------------------------------------------------ frame and ring

class Frame(object):
    """Local (axis up, x across) <-> drawing coordinates; ``mirror`` = -1 flips x across the axis."""

    def __init__(self, axis='top', mirror=1):
        if axis not in ('top', 'bottom', 'left', 'right'):
            raise ValueError('axis must be top, bottom, left or right')
        self.axis, self.mirror = axis, 1 if mirror >= 0 else -1
        self.sideways = axis in ('left', 'right')
        self.sign = 1 if axis in ('top', 'right') else -1

    def point(self, p):
        across, up = self.mirror * p[0], self.sign * p[1]
        return [_r(up), _r(across)] if self.sideways else [_r(across), _r(up)]

    def world(self, points):
        return [self.point(p) for p in points]

    def local(self, points):
        if self.sideways:
            return [[_r(self.mirror * y), _r(self.sign * x)] for x, y in points]
        return [[_r(self.mirror * x), _r(self.sign * y)] for x, y in points]

    def box(self, box):
        (x0, y0), (x1, y1) = self.world([box[:2], box[2:]])
        return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]

    def local_box(self, box):
        (x0, y0), (x1, y1) = self.local([box[:2], box[2:]])
        return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


class Ring(object):
    """The +x half of one ring, from the axis outwards, plus the part of it a landing may use.

    ``span`` = (t_min, t_max): allowed arc positions of a landing *centre* (default: the whole half ring).
    ``mirror_width``: wire width of the -x half when another winding owns it (default: ``width``).
    """

    def __init__(self, points, width, grid, span=None, mirror_width=None):
        self.grid = grid
        self.points = _clean([[round(x / grid) * grid, round(y / grid) * grid] for x, y in points])
        self.width = float(width)
        self.mirror_width = self.width if mirror_width is None else float(mirror_width)
        self.length = _length(self.points)
        self.top = self.points[0][1]
        self.flat = self.points[1][0]                    # half length of the edge on the axis
        self.span = tuple(span) if span else (0.0, self.length)

    @classmethod
    def octagon(cls, radius, width, grid, span=None, mirror_width=None):
        r = round(radius / grid) * grid
        c = round(TAN * r / grid) * grid
        return cls([[0, r], [c, r], [r, c], [r, -c], [c, -r], [0, -r]], width, grid, span, mirror_width)

    @classmethod
    def square(cls, radius, width, grid, span=None, mirror_width=None):
        r = round(radius / grid) * grid
        return cls([[0, r], [r, r], [r, -r], [0, -r]], width, grid, span, mirror_width)

    def at(self, t):
        """On-grid centreline point at arc position t."""
        return point_at(self.points, t, self.grid)

    def snap(self, t):
        """Arc position of the on-grid point nearest to t (cutting there gives the same point from either side)."""
        point, here = self.at(t), 0.0
        for a, b in zip(self.points, self.points[1:]):
            if common._on_segment(point, a, b, 1e-6):
                return here + math.hypot(point[0] - a[0], point[1] - a[1])
            here += math.hypot(b[0] - a[0], b[1] - a[1])
        return t

    def arc(self, start, stop, side=1):
        """Centreline between two arc positions (measured from this axis), on the +x (side 1) or -x half."""
        line = part_of(self.points, start, stop, self.grid)
        return line if side > 0 else _mirror(line)

    def with_span(self, low=None, high=None):
        ring = Ring(self.points, self.width, self.grid, self.span, self.mirror_width)
        ring.span = (max(self.span[0], low if low is not None else self.span[0]),
                     min(self.span[1], high if high is not None else self.span[1]))
        return ring


def point_at(points, t, grid):
    here = 0.0
    for a, b in zip(points, points[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if t <= here + length + 1e-9 or (a is points[-2] and b is points[-1]):
            reach = max(abs(dx), abs(dy))
            step = round(max(0.0, min(1.0, (t - here) / length)) * reach / grid) * grid
            ux, uy = (dx > 1e-9) - (dx < -1e-9), (dy > 1e-9) - (dy < -1e-9)
            return [_r(a[0] + ux * step), _r(a[1] + uy * step)]
        here += length
    return list(points[-1])


def part_of(points, start, stop, grid):
    """The piece of a polyline between two arc positions, both ends on grid."""
    out, here = [point_at(points, start, grid)], 0.0
    for a, b in zip(points, points[1:]):
        here += math.hypot(b[0] - a[0], b[1] - a[1])
        if start + grid / 2 < here < stop - grid / 2:
            out.append(b)
    out.append(point_at(points, stop, grid))
    return _clean(out)


# ------------------------------------------------------------------------------------------------ obstacles

def _pieces(points, width):
    """Convex mitred pieces of a stroked polyline: [(polygon, bbox)]."""
    edge = common._stroke(points, width)
    half = len(edge) // 2
    left, right = edge[:half], edge[half:][::-1]
    out = []
    for i in range(half - 1):
        poly = [left[i], left[i + 1], right[i + 1], right[i]]
        out.append((poly, common._bbox(poly)))
    return out


class Shape(object):
    """Metal a landing must keep ``spacing`` away from (local coordinates; convex pieces)."""

    def __init__(self, metals, pieces, spacing, name='', parallel=False):
        self.metals = frozenset([metals] if isinstance(metals, str) else metals)
        self.parallel = parallel            # a ring beside the wire: what is too close to it stays so along the edge
        self.pieces, self.spacing, self.name = pieces, float(spacing), name


def path_shape(metals, points, width, spacing, name='path'):
    return Shape(metals, _pieces(_clean(points), width), spacing, name)


def box_shape(metals, box, spacing, name='box'):
    x0, y0, x1, y1 = box
    return Shape(metals, [(common._rect(box), [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)])], spacing, name)


def polygon_shape(metals, points, spacing, name='polygon'):
    """A convex polygon, or any polygon taken as it is (distances stay exact for simple polygons)."""
    return Shape(metals, [(points, common._bbox(points))], spacing, name)


def rect_distance(box, poly, limit):
    """geometry.polygon_distance of an upright rectangle and a simple polygon, exact up to ``limit`` (faster)."""
    x0, y0, x1, y1 = box
    if common._point_inside([x0, y0], poly):
        return 0.0
    best = limit + 1e-6
    a = poly[-1]
    for b in poly:
        (ax, ay), (bx, by) = a, b
        dx = max((ax if ax < bx else bx) - x1, x0 - (ax if ax > bx else bx), 0.0)
        dy = max((ay if ay < by else by) - y1, y0 - (ay if ay > by else by), 0.0)
        a = b
        gap = math.hypot(dx, dy) if dx and dy else dx or dy
        if gap >= best:
            continue
        if ax == bx or ay == by:
            best = gap                                      # the edge is its own bounding box
        else:
            ux, uy = bx - ax, by - ay
            length = math.hypot(ux, uy)
            sides = [ux * (cy - ay) - uy * (cx - ax) for cx, cy in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            low, high = min(sides), max(sides)
            if low <= 0.0 <= high and gap <= 1e-9:
                return 0.0
            # The closest corner when it projects inside the edge, else an end of the edge against the rectangle.
            for px, py in ((ax, ay), (bx, by)):
                best = min(best, math.hypot(max(x0 - px, px - x1, 0.0), max(y0 - py, py - y1, 0.0)))
            for (cx, cy), side in zip(((x0, y0), (x1, y0), (x1, y1), (x0, y1)), sides):
                if abs(side) < best * length and 0.0 < (cx - ax) * ux + (cy - ay) * uy < length * length:
                    best = abs(side) / length
        if best <= 1e-9:
            return 0.0
    return best


def _deficit(box, metals, shapes, stop=None):
    """(largest spacing deficit, the shape) of a rectangle against shapes on any of ``metals``."""
    worst, name = 0.0, None
    for shape in shapes:
        if not (shape.metals & metals):
            continue
        need = shape.spacing
        for poly, bb in shape.pieces:
            dx = max(bb[0] - box[2], box[0] - bb[2], 0.0)
            dy = max(bb[1] - box[3], box[1] - bb[3], 0.0)
            if dx * dx + dy * dy >= (need - worst) * (need - worst) - 1e-12:
                continue
            distance = rect_distance(box, poly, need)
            if need - distance > worst + EPS:
                worst, name = need - distance, shape
    return worst, name


def _near(shapes, metals, box):
    """The shapes on ``metals`` with only those pieces that a rectangle inside ``box`` can come too close to."""
    out = []
    for shape in shapes:
        if shape.metals & metals:
            need = shape.spacing
            pieces = [(poly, bb) for poly, bb in shape.pieces
                      if bb[0] - box[2] < need and box[0] - bb[2] < need and bb[1] - box[3] < need and box[1] - bb[3] < need]
            if pieces:
                out.append(Shape(shape.metals, pieces, need, shape.name, shape.parallel))
    return out


def _inside(point, piece):
    poly = piece[0]
    signs = [common._cross(a, b, point) for a, b in zip(poly, poly[1:] + poly[:1])]
    return all(v >= -1e-7 for v in signs) or all(v <= 1e-7 for v in signs)


# ------------------------------------------------------------------------------------------------ landing pads

class Pads(object):
    """Landings of the native via stack ``lower``-``upper`` for a wire of ``width``.

    ``options(vertical)``: [(along x, along y, landing_length)] for a wire that runs horizontally / vertically in the
    *drawing*, the full (at least square) landing first, then shorter ones down to the two-cut minimum of the
    rules.  Every size is what GeometryBuilder.landing_size gives, so the drawn stack is exactly the planned box.
    ``metals``: every metal the stack touches.
    """

    def __init__(self, builder, lower, upper, width, shorter=True):
        self.lower, self.upper, self.width, self.grid = lower, upper, float(width), builder.grid
        chain = common._chain(builder.technology, lower, upper)
        self.ok = False
        self.metals = frozenset(m for via in chain or () for m in (via['lower'], via['upper']))
        self._options = {}
        for vertical in (False, True):
            full = builder.landing_size(lower, upper, width, winding=not vertical, vertical=vertical)
            if full is None:
                return
            sizes = [(full[0], full[1], None)]
            if shorter:
                least = builder.landing_size(lower, upper, width, landing_length=builder.grid, vertical=vertical)
                along = 1 if vertical else 0
                for fraction in (0.5, 0.0):
                    length = builder.grid_ceil(least[along] + fraction * (full[along] - least[along]))
                    size = builder.landing_size(lower, upper, width, landing_length=length, vertical=vertical)
                    if size[along] < sizes[-1][along] - 2 * builder.grid:
                        sizes.append((size[0], size[1], length))
            self._options[vertical] = sizes
        # On a 45-degree wire an elongated pad would let the wire leave through one side only (acute wedge).
        self._diagonal = [size for size in self._options[False] if abs(size[0] - size[1]) / 2 / ROOT2 <= self.width / 2 - self.grid]
        if not self._diagonal:
            edge = max(self._options[False][0][:2])
            size = builder.landing_size(lower, upper, edge, landing_length=edge)
            self._diagonal = [(size[0], size[1], edge, edge)]
        # The square inscribed in the wire: smaller, but nothing sticks out beside a 45-degree wire.
        edge = math.ceil(self.width / ROOT2 / (2 * self.grid) - 1e-6) * 2 * self.grid
        size = builder.landing_size(lower, upper, edge, landing_length=edge)
        if size and max(size) <= edge + 1e-8 and edge < self._diagonal[-1][0] - 1e-8:
            self._diagonal.append((edge, edge, edge, edge))
        # No square wider than its metals allow (a long, narrow pad is fine there, its square is not).
        widest = min([rule for rule in (common._rule_number(builder.rules[m], 'max_width') for m in self.metals) if rule > 0]
                     or [float('inf')])
        self._diagonal = [size for size in self._diagonal
                          if min(size[:2]) <= max(widest, min(self._options[False][0][:2])) + 1e-9]
        self.ok = True

    def diagonal_options(self):
        """[(along x, along y, landing_length[, stack width])] for a landing on a 45-degree edge."""
        return self._diagonal

    def options(self, vertical=False):
        return self._options[bool(vertical)]

    def turned(self, vertical=False):
        """The landings of the other wire direction, for a wire along ``vertical``: long side across the wire.

        Only those that are shorter along the wire than its own options (little room before a turn, free space beside)."""
        along = 1 if vertical else 0
        least = min(size[along] for size in self.options(vertical))
        return [size for size in self.options(not vertical) if size[along] < least - 2 * self.grid]

    def across(self):
        """Smallest size of the landing across the wire (> width: the pad is wider than the wire)."""
        return self._options[False][0][1]


class Landing(object):
    """One landing site.  Local: ``point`` on the ring centreline, ``origin`` = pad centre, ``box``.

    ``edge``: 'flat' (the edge on the axis), 'side' (a further horizontal/vertical edge) or 'diagonal'.
    ``direction``: 'horizontal', 'vertical' or 'diagonal' as drawn.  ``t``: arc position on the ring.
    """

    def __init__(self, pads, frame, t, point, origin, box, option, vertical, edge, diagonal, cost, turned=False):
        self.pads, self.frame, self.t, self.point, self.origin, self.box = pads, frame, t, point, origin, box
        self.size, self.landing_length, self.vertical = option[:2], option[2], vertical
        self.stack_width = option[3] if len(option) > 3 else pads.width
        self.edge, self.diagonal, self.cost = edge, diagonal, cost
        self.turned = turned            # long side across the wire: ``vertical`` (the via array) is not the wire's direction
        self.across = self.size[0 if vertical != turned else 1]

    @property
    def direction(self):
        return 'diagonal' if self.diagonal else 'vertical' if self.vertical != self.turned else 'horizontal'

    @property
    def world_origin(self):
        return self.frame.point(self.origin)

    @property
    def world_point(self):
        return self.frame.point(self.point)

    @property
    def world_box(self):
        return self.frame.box(self.box)

    def shape(self, spacing, name='landing', mirror=False):
        """This pad as an obstacle in *local* coordinates of its own frame."""
        box = [-self.box[2], self.box[1], -self.box[0], self.box[3]] if mirror else self.box
        return box_shape(self.pads.metals, box, spacing, name)

    def draw(self, builder, part, net, side=1, share_limit=None):
        """add_via_stack at this site (side=-1: at its mirror image across the axis)."""
        origin = self.frame.point([side * self.origin[0], self.origin[1]])
        return builder.add_via_stack(origin, self.pads.lower, self.pads.upper, self.stack_width, part, net,
                                     landing_length=self.landing_length, vertical=self.vertical, share_limit=share_limit)

    def record(self):
        offset = [self.origin[0] - self.point[0], self.origin[1] - self.point[1]]
        return dict(edge=self.edge, direction=self.direction, position=_r(self.t), point=self.world_point,
                    origin=self.world_origin, pad=[self.size[0], self.size[1]], wire_width=self.pads.width,
                    pad_offset=_r(max(offset, key=abs)))


def biased_pad(pads, point, vertical, low, high, grid=None):
    """A pad on a straight wire with limited room on each side of it.

    ``point``: contact on the wire centreline (drawing coordinates); ``vertical``: the wire runs along y;
    ``low`` / ``high``: how far metal may reach beyond the *wire edge* towards smaller / larger x (vertical wire) or y.
    Returns dict(origin, box, size, landing_length, overhang=(low, high)) with the pad centred when both sides allow
    it, else shifted to the free side; or dict(short=um) when even that does not fit.
    """
    grid = grid or pads.grid
    size = pads.options(vertical)[0]
    across = size[0] if vertical else size[1]
    extra = max(0.0, across - pads.width)
    low, high = max(0.0, low), max(0.0, high)
    if extra > low + high + EPS:
        return dict(short=_r(extra - low - high))
    shift = 0.0
    if extra / 2 > high + EPS:
        shift = -math.ceil((extra / 2 - high) / grid - 1e-6) * grid
    elif extra / 2 > low + EPS:
        shift = math.ceil((extra / 2 - low) / grid - 1e-6) * grid
    origin = [_r(point[0] + shift), _r(point[1])] if vertical else [_r(point[0]), _r(point[1] + shift)]
    box = [_r(origin[0] - size[0] / 2), _r(origin[1] - size[1] / 2), _r(origin[0] + size[0] / 2), _r(origin[1] + size[1] / 2)]
    return dict(origin=origin, box=box, size=size[:2], landing_length=size[2],
                overhang=(_r(extra / 2 - shift), _r(extra / 2 + shift)))


def find_landing(path, start, stop, base, pads, shapes, spacing, frame, grid, both_sides=False, first_edge=None,
                 diagonal=True, flat_end=None, cut_width=None, wire_widths=None):
    """First place on ``path`` between arc positions start..stop where a landing fits; (Landing, shortage).

    ``path``: local polyline the wire follows (the crossing metal before the landing, the body metal after it).
    ``base``: arc position of the ring's axis point on ``path`` (so Landing.t = position - base).
    ``shapes``: obstacles; ``spacing``: same-net notch spacing; ``both_sides``: the mirror image must fit as well.
    ``cut_width``: widest wire cut at this position (default: the pad's wire); it sets the distance to the turns.
    ``wire_widths``: (width of the wire before the landing, width of the one after it) along ``path``, when they are not
    the pad's own width -- in a window: (underpass, ring on the body metal).  Each side of the pad is checked for
    notches against the wire that really leaves there.
    Straight edges are tried first with the full pad, then with shorter pads, then with the pad
    turned across the wire, then the 45-degree edges.  Public: builders also place inner leads and taps with it.
    """
    width = 2 * round(pads.width / grid / 2) * grid             # as drawn: an odd number of grid steps cannot be halved
    snap = lambda value: _r(round(value / grid) * grid)
    wires = tuple(2 * round(w / grid / 2) * grid for w in wire_widths) if wire_widths else (width, width)
    before_after = [_pieces(path, w) for w in wires] if wires[0] != wires[1] else [_pieces(path, wires[0])] * 2
    segments, here = [], 0.0
    for i, (a, b) in enumerate(zip(path, path[1:])):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if here + length > start + grid / 2 and here < stop - grid / 2:
            segments.append((i, a, b, here, length))
        here += length
    shortage, blocker = [float('inf')], [None]
    mitre = [0.0] * len(path)
    for i in range(1, len(path) - 1):
        a, b, c = path[i - 1:i + 2]
        angle = abs(math.atan2(common._cross(a, b, c), (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])))
        mitre[i] = max(width, cut_width or 0.0, *wires) / 2 * math.tan(angle / 2) + 2 * grid

    def corners_ok(box, i, ux, uy, reaches):
        """Deficit of the notch between a pad and the wire after a turn (0: none).

        On the side the wire turns to, the pad's corner is either inside the metal, or far enough from the next
        segment; anything between leaves an acute wedge.
        """
        worst = 0.0
        for j, end in ((i - 1, -1), (i + 1, 1)):
            wire = 0 if end < 0 else 1
            pieces, width = before_after[wire], wires[wire]
            if not 0 <= j < len(pieces):
                continue
            a, b = path[j], path[j + 1]
            away = (b[0] - a[0], b[1] - a[1]) if end > 0 else (a[0] - b[0], a[1] - b[1])
            turn = -uy * away[0] + ux * away[1]             # > 0: the wire turns to its left normal
            if abs(turn) < 1e-9:
                continue
            side = 1 if turn > 0 else -1
            nx, ny = -uy * side, ux * side
            over = reaches[side] - width / 2
            corner = [box[2] if end * ux + nx > 0 else box[0], box[3] if end * uy + ny > 0 else box[1]]
            if _inside(corner, pieces[j]) or (over <= 1e-9 and _inside(corner, pieces[i])):
                continue
            # A pad that reaches past the inner corner without ending inside the next segment: its long side and that
            # segment cross in an acute wedge, however far the pad's end lies beyond it.
            vertex = path[i + 1] if end > 0 else path[i]
            beyond = end * (ux * (corner[0] - vertex[0]) + uy * (corner[1] - vertex[1])) + \
                width / 2 * abs(turn) / (math.hypot(*away) + ux * away[0] * end + uy * away[1] * end)
            if beyond > 1e-9:
                worst = max(worst, beyond + spacing)
                continue
            # The pad's edge across the wire, from the wire's own edge out to the corner, against the next segment:
            # its root is the closest point when the wire turns 45 degrees towards the overhang.
            reach = max(over, 0.0)
            root = [corner[0] - nx * reach, corner[1] - ny * reach]
            distance = min(0.0 if common._segments_intersect(root, corner, p, q) else
                           min(common._point_segment_distance(corner, p, q), common._point_segment_distance(root, p, q),
                               common._point_segment_distance(p, root, corner))
                           for p, q in zip(pieces[j][0], pieces[j][0][1:] + pieces[j][0][:1]))
            worst = max(worst, spacing - distance)
        return worst

    def march(segment, option, shift, straight):
        i, a, b, begin, length = segment
        ux, uy = ((b[0] - a[0] > 1e-9) - (b[0] - a[0] < -1e-9)), ((b[1] - a[1] > 1e-9) - (b[1] - a[1] < -1e-9))
        unit = grid if straight else grid * ROOT2
        # Both halves of the wire are cut here: keep off the turns by the mitre, so neither piece starts inside one.
        low = max(start - begin, mitre[i])
        high = min(stop - begin, length - mitre[i + 1])
        px, py = option[:2]
        if not straight:
            # The whole pad on the 45-degree edge, so the wire leaves it through two opposite corners.
            half = (px + py) / 2 / ROOT2 + (0.0 if max(px, py) <= min(wires) / ROOT2 + 3 * grid else max(mitre[i], mitre[i + 1]))
            low, high = max(low, half), min(high, length - half)
        d, name, beside = math.ceil(low / unit - 1e-6) * unit, None, None
        if d > high + 1e-6:
            if d - high < shortage[0]:
                shortage[0], blocker[0] = d - high, 'turn of the ring'
            return None
        reach = [abs(shift[k]) + option[k] / 2 + grid for k in (0, 1)]
        sweep = [min(a[0], b[0]) - reach[0], min(a[1], b[1]) - reach[1], max(a[0], b[0]) + reach[0], max(a[1], b[1]) + reach[1]]
        around = _near(shapes, pads.metals, sweep)
        across = _near(shapes, pads.metals, [-sweep[2], sweep[1], -sweep[0], sweep[3]]) if both_sides else ()
        for count in range(400):
            if d > high + 1e-6:
                break
            steps = d / unit * grid
            point = [_r(a[0] + ux * steps), _r(a[1] + uy * steps)]
            origin = [_r(point[0] + shift[0]), _r(point[1] + shift[1])]
            box = [snap(origin[0] - px / 2), snap(origin[1] - py / 2), snap(origin[0] + px / 2), snap(origin[1] + py / 2)]
            need, name = _deficit(box, pads.metals, around)
            if both_sides and need <= EPS:
                need, name = _deficit([-box[2], box[1], -box[0], box[3]], pads.metals, across)
            if need <= EPS and straight:
                reaches = {side: max(side * (-uy * (x - point[0]) + ux * (y - point[1]))
                                     for x, y in (box[:2], box[2:])) for side in (1, -1)}
                need, name = corners_ok(box, i, ux, uy, reaches), None
                for wire, room, keep in ((wires[0], d, mitre[i]), (wires[1], length - d, mitre[i + 1])):
                    # A wire that sticks out beside the pad runs on straight for its own width, not a sliver before a turn.
                    if keep and min(reaches.values()) < wire / 2 - 1.5 * grid:
                        need = max(need, wire + keep - room)
            if need <= EPS and not straight:
                # Its two free corners against the next edges of the ring.
                for corner in ([box[2], box[1]], [box[0], box[3]]) if ux == uy else ([box[0], box[1]], [box[2], box[3]]):
                    if all(any(_inside(corner, pieces[j]) for j in (i - 1, i, i + 1) if 0 <= j < len(pieces))
                           for pieces in before_after):
                        continue
                    for j, pieces in ((i - 1, before_after[0]), (i + 1, before_after[1])):
                        if 0 <= j < len(pieces) and not _inside(corner, pieces[j]) and not _inside(corner, pieces[i]):
                            distance = min(common._point_segment_distance(corner, p, q)
                                           for p, q in zip(pieces[j][0], pieces[j][0][1:] + pieces[j][0][:1]))
                            need, name = max(need, spacing - distance), None
            if need <= EPS:
                return point, origin, box, begin + d
            beside, before = (need if name is not None and name.parallel and straight else None), beside
            if beside is not None and before is not None and abs(beside - before) < 1e-6:
                # Too close to the ring beside it, and moving along the edge does not change that.
                if need < shortage[0]:
                    shortage[0], blocker[0] = need, name.name
                return None
            d += max(unit, math.ceil(max(need, width / 20 if count > 12 else 0) / unit - 1e-6) * unit)
        if d - high < shortage[0]:
            shortage[0], blocker[0] = d - high, name.name if name is not None else 'turn of the ring'
        return None

    def attempt(want_straight, index):
        for segment in segments:
            i, a, b, begin, length = segment
            straight = abs(a[0] - b[0]) < 1e-9 or abs(a[1] - b[1]) < 1e-9
            if straight != want_straight:
                continue
            along_y = abs(a[0] - b[0]) < 1e-9
            vertical = (along_y != frame.sideways) if straight else False
            options = pads.options(vertical) if straight else pads.diagonal_options()
            own = len(options)
            if straight:
                options = options + pads.turned(vertical)
            if index >= len(options):
                continue
            option, turned = options[index], index >= own
            if turned:
                vertical = not vertical
            # local size: a sideways frame exchanges x and y
            local = (option[1], option[0]) if frame.sideways else option[:2]
            if straight:
                slides = [0.0]
                for wire in sorted({width, *wires}, reverse=True):
                    extra = (local[0] if along_y else local[1]) - wire
                    edge = math.ceil(max(0.0, extra / 2) / grid - 1e-6) * grid
                    slides += [edge, -edge] if edge > 0 else []
                shifts = [[s, 0.0] if along_y else [0.0, s] for s in slides]
            else:
                ux, uy = (1 if b[0] > a[0] else -1), (1 if b[1] > a[1] else -1)
                step = math.floor(width / 2 / ROOT2 / 2 / grid) * grid
                # Both corners of the wire's end stay under the pad, and the wire leaves over the pad's corners.
                shifts = [shift for shift in [[0.0, 0.0]] + [[-uy * k * step, ux * k * step] for k in (1, -1, 2, -2) if step > 0]
                          if abs(shift[0]) + max(width, *wires) / 2 / ROOT2 <= local[0] / 2 - grid / 2 and
                          abs(shift[1]) + max(width, *wires) / 2 / ROOT2 <= local[1] / 2 - grid / 2 and
                          all(abs(-uy * (shift[0] + e * ux * local[0] / 2) + ux * (shift[1] + e * uy * local[1] / 2)) / ROOT2
                              <= wire / 2 - grid / 2 for e, wire in ((1, wires[1]), (-1, wires[0])))]
            found = None
            for shift in shifts:
                site = march(segment, local, shift, straight)
                if site and (found is None or site[3] < found[0][3] - width / 4):
                    found = site, shift
            if found:
                (point, origin, box, position), shift = found
                edge = 'diagonal' if not straight else 'flat' if (flat_end is not None and position <= flat_end + 1e-9) else 'side'
                penalty = index * width + (0 if straight else 2 * width)
                return Landing(pads, frame, position - base, point, origin, box, option, vertical, edge, not straight, penalty, turned)
        return None

    count = max([len(pads.options(v)) + len(pads.turned(v)) for v in (False, True)] + [len(pads.diagonal_options())])
    for want_straight in (True, False) if diagonal else (True,):
        for index in range(count):
            site = attempt(want_straight, index)
            if site:
                return site, 0.0, None
    missing = shortage[0] if math.isfinite(shortage[0]) else max(grid, start - stop)
    return None, missing, blocker[0] or 'end of the usable part of the ring'


# ------------------------------------------------------------------------------------------------ one window

class Cross(object):
    """An X between rings ``outer`` and ``inner`` (keys of ``rings``).

    ``width``: bridge width; ``pads``: Pads of both landings, or (outer Pads, inner Pads) when the rings differ in width.
    ``over_width``: width of the body bridge when it differs from the underpass (the two halves of a ring may belong to
    different windings); see also Ring.mirror_width.
    """

    def __init__(self, name, outer, inner, width, pads, over_width=None):
        self.name, self.outer, self.inner, self.width = name, outer, inner, float(width)
        self.over_width = self.width if over_width is None else float(over_width)
        self.widest = max(self.width, self.over_width)
        self.pads = tuple(pads) if isinstance(pads, (tuple, list)) else (pads, pads)


class Hop(object):
    """Ring ``ring`` is continuous across the window but passes it on another metal (``pads.upper``)."""

    def __init__(self, name, ring, pads, minimum=0.0):
        self.name, self.ring, self.pads, self.minimum = name, ring, pads, float(minimum)


class CrossPlan(object):
    """Drawing coordinates: ``under`` / ``over`` run from the outer landing to the inner one (mirror images);
    ``outer`` / ``inner`` are the Landings of the underpass, at +x / -x of the local frame."""

    def __init__(self, cross, frame, line, outer, inner, crossing_height):
        self.cross, self.frame, self.outer, self.inner = cross, frame, outer, inner
        self.local_under, self.local_over = line, _mirror(line)
        self.under, self.over = frame.world(line), frame.world(_mirror(line))
        self.length = _length(line)
        self.crossing_height = crossing_height

    @property
    def mode(self):
        edges = {self.outer.edge, self.inner.edge}
        wide = any(l.across > l.pads.width + 1e-8 for l in (self.outer, self.inner) if not l.diagonal)
        return ('flat' if edges == {'flat'} else 'folded') + ('_wide_pad' if wide else '')

    def record(self):
        return dict(mode=self.mode, rings=[self.cross.outer, self.cross.inner], axis=self.frame.axis,
                    outer=self.outer.record(), inner=self.inner.record(), bridge_length=_r(self.length),
                    crossing_point=self.frame.point([0, self.crossing_height]))


class HopPlan(object):
    """A ring that passes the window on the hop metal between two mirrored landings."""

    def __init__(self, hop, frame, landing, ring):
        self.hop, self.frame, self.landing = hop, frame, landing
        half = ring.arc(0.0, landing.t)
        self.line = frame.world(_clean(_mirror(half)[::-1] + half))
        self.length = _length(self.line)

    def record(self):
        item = self.landing.record()
        return dict(item, mode='flat' if self.landing.edge == 'flat' else 'folded', ring=self.hop.ring,
                    axis=self.frame.axis, hop_length=_r(self.length))


class WindowPlan(object):
    def __init__(self, rings, frame):
        self.ok, self.rings, self.frame = False, rings, frame
        self.crosses, self.hops = {}, {}
        self.short, self.where, self.blocker, self.cost = 0.0, None, None, 0.0
        self.pads = []                      # local box shapes of every landing (for the next window)

    def split(self, key):
        """Arc position where ring ``key`` changes metal at this axis (None: it stays on the body metal)."""
        for plan in self.crosses.values():
            if plan.cross.outer == key:
                return plan.outer.t
            if plan.cross.inner == key:
                return plan.inner.t
        for plan in self.hops.values():
            if plan.hop.ring == key:
                return plan.landing.t
        return None

    def arc(self, key, side=1, start=None, to=0.0):
        """Body-metal part of half ring ``key`` (drawing coordinates) from this window's landing to ``to`` um
        before the far end of its polyline.  side: +1 / -1 in the local frame (before Frame.mirror)."""
        ring = self.rings[key]
        begin = start if start is not None else (self.split(key) or 0.0)
        return self.frame.world(ring.arc(begin, ring.length - to, side))

    def blocks(self, spacing, frame=None):
        """The landings of this window as obstacles for a window with another frame (local shapes of that frame)."""
        out = []
        for landing, sides in [(p, (1,)) for x in self.crosses.values() for p in (x.outer, x.inner)] + \
                              [(h.landing, (1, -1)) for h in self.hops.values()]:
            for side in sides:
                box = landing.box if side > 0 else [-landing.box[2], landing.box[1], -landing.box[0], landing.box[3]]
                world = self.frame.box(box)
                out.append(box_shape(landing.pads.metals, frame.local_box(world) if frame else world, spacing, 'landing'))
        return out

    def record(self):
        return dict(crossovers=[plan.record() for plan in self.crosses.values()],
                    hops=[plan.record() for plan in self.hops.values()])


def _diagonal(outer, inner, height, width, spacing):
    """Centreline from the far end of the outer half ring (+x) to that of the inner one (-x) through (0, height).

    Three parts: on the outer ring, from the departure point down the diagonal, on the inner ring from the arrival
    point.  Heights run from the inner edge's own y (diagonal lands on the axis) to inner.top + inner.flat
    (diagonal collinear with the inner ring's 45-degree edge).  A number instead: um by which the outer edge is
    too short to leave it.
    """
    departure = outer.top - height
    down = lambda value: math.floor(value / outer.grid - 1) * outer.grid
    room = down(outer.flat - TAN * width)
    if departure > room + 1e-9:
        # A radial piece runs beside the ring's next edge: keep the notch between them open.
        square = len(outer.points) > 2 and abs(outer.points[2][0] - outer.points[1][0]) < 1e-9
        beside = outer.flat - (width if square else width / ROOT2) - spacing
        room = min(down(beside), down(departure - width / 2))       # and no radial piece inside the turn's mitre
        # The outer edge ends before the diagonal reaches it: leave radially first, then turn.
        if room < 0:
            return -room
        lead = [[_r(room), outer.top], [_r(room), _r(height + room)]]
    else:
        lead = [[_r(departure), outer.top]]
    arrival = height - inner.top
    tail = _mirror(inner.points[1:])
    if arrival < inner.flat - 1e-9:
        tail = [[_r(-arrival), inner.top]] + tail
    return outer.points[1:][::-1], lead, tail


def _last_meeting(points, lines):
    """Arc position of the last point where any of ``lines`` meets the polyline ``points`` (0: nowhere)."""
    last, here = 0.0, 0.0
    for a, b in zip(points, points[1:]):
        for line in lines:
            for c, d in zip(line, line[1:]):
                if max(c[0], d[0]) < min(a[0], b[0]) - EPS or min(c[0], d[0]) > max(a[0], b[0]) + EPS or \
                        max(c[1], d[1]) < min(a[1], b[1]) - EPS or min(c[1], d[1]) > max(a[1], b[1]) + EPS:
                    continue
                if common._segments_intersect(a, b, c, d):
                    x, y = common._line_intersection(a, [b[0] - a[0], b[1] - a[1]], c, [d[0] - c[0], d[1] - c[1]])
                    last = max(last, here + math.hypot(x - a[0], y - a[1]))
        here += math.hypot(b[0] - a[0], b[1] - a[1])
    return last


def _heights(crosses, rings, gaps, spacing, grid):
    """Candidate heights (y of the bridges' crossing point) for all crosses of a window, best guess first."""
    limits, guesses = [], []
    for cross in crosses:
        outer, inner = rings[cross.outer], rings[cross.inner]
        low, high = inner.top, min(outer.top, inner.top + inner.flat)
        limits.append((low, max(low, high)))
        pad = cross.pads[1].options(False)[0]
        need = (pad[0] + pad[1]) / 2 + ROOT2 * (cross.over_width / 2 + spacing)
        # plain: lowest diagonal that still leaves the outer edge directly, without a radial stub.
        guesses.append(dict(middle=(outer.top + inner.top) / 2, low=inner.top + need / 2, high=high,
                            plain=outer.top - outer.flat + TAN * cross.widest + 2 * grid))

    def settle(style, upward):
        values = [0.0] * len(crosses)
        order = range(len(crosses) - 1, -1, -1) if upward else range(len(crosses))
        for i in order:
            low, high = limits[i]
            value = min(max(guesses[i][style], low), high)
            for j, gap in gaps[i].items():
                if upward and j > i:
                    value = max(value, values[j] + gap)
                if not upward and j < i:
                    value = min(value, values[j] - gap)
            value = (math.ceil(value / grid - 1e-6) if upward else math.floor(value / grid + 1e-6)) * grid
            if not low - grid <= value <= high + grid:
                return None
            value = min(max(value, low), high)
            inner = rings[crosses[i].inner]
            jog = inner.top + inner.flat - value
            if 1e-9 < jog < crosses[i].widest / 2 and not any(j < i for j in gaps[i]):
                value = min(high, inner.top + inner.flat)       # no stub shorter than half the width: go collinear
            values[i] = _r(value)
        for i in range(len(crosses)):
            for j, gap in gaps[i].items():
                if j > i and values[i] - values[j] < gap - 1e-6:
                    return None
        return tuple(values)

    out = []
    for style in ('middle', 'low', 'plain', 'high'):
        for upward in (True, False):
            values = settle(style, upward)
            if values and values not in out:
                out.append(values)
    return out


def plan_window(rings, crosses, hops=(), spacing=0.0, frame=None, obstacles=(), margin=None, heights=None,
                straight_only=False):
    """Plan every X and hop of one window; see the module docstring.  Returns a WindowPlan (``ok`` tells).

    rings      {key: Ring}: every ring that passes this side, also those without an X (they are obstacles).
    crosses    [Cross], outermost first.  Two X whose radial ranges overlap get parallel diagonals.
    hops       [Hop]: rings that lie between the two rings of an X must be here.
    spacing    um, or {metal: um}: same-layer spacing for the widths involved.
    obstacles  Shapes in local coordinates (Frame.local_box / Frame.local); e.g. other landings, TAP leads, legs.
    heights    fixed crossing heights (one per cross) instead of the automatic candidates.
    straight_only  never land on a 45-degree edge.
    """
    frame = frame or Frame()
    plan = WindowPlan(rings, frame)
    grid = next(iter(rings.values())).grid
    margin = 2 * grid if margin is None else margin
    values = spacing if isinstance(spacing, dict) else None

    def clear(metals):
        base = max([values.get(m, 0.0) for m in metals] or [0.0]) if values is not None else float(spacing)
        return base + margin
    crosses, hops = list(crosses), list(hops)
    if not crosses:
        raise ValueError('plan_window needs at least one X')
    crossing_metals = {c.name: (c.pads[0].lower, c.pads[0].upper) for c in crosses}
    tightest = max(clear(crossing_metals[c.name]) for c in crosses)

    static = {}

    # The full rings are obstacles of every other ring's landing, no closer than they are drawn anyway.
    # ``side``: the half on which the landing lies, 0 for both.
    def ring_shapes(key, metals, side):
        if (key, metals, side) in static:
            return static[(key, metals, side)]
        out, own = [], rings[key]
        mine = {1: own.width, -1: own.mirror_width, 0: max(own.width, own.mirror_width)}[side]
        for other, ring in rings.items():
            if other == key:
                continue
            for points, width in ((ring.points, ring.width), (_mirror(ring.points), ring.mirror_width)):
                gap = abs(ring.top - own.top) - (width + mine) / 2
                out.append(Shape(metals, _pieces(points, width), min(clear(metals), max(gap - grid, 0.0)),
                                 'ring %s' % (other,), parallel=True))
        static[(key, metals, side)] = out
        return out

    gaps = [dict() for unused in crosses]
    for i, a in enumerate(crosses):
        for j, b in enumerate(crosses):
            if i < j and rings[b.outer].top > rings[a.inner].top:
                gaps[i][j] = gaps[j][i] = ROOT2 * (max(a.width + b.width, a.over_width + b.over_width) / 2 + tightest)
    choices = [tuple(heights)] if heights is not None else _heights(crosses, rings, gaps, tightest, grid)
    best, failure = None, None
    for choice in choices:
        paths, bridges = [], []
        for cross, height in zip(crosses, choice):
            outer, inner = rings[cross.outer], rings[cross.inner]
            parts = _diagonal(outer, inner, height, cross.widest, tightest)
            if isinstance(parts, float):
                break
            head, lead, tail = parts
            path = _clean(head + lead + tail)
            paths.append((path, _length(_clean(head + lead[:1])), _length(_clean(lead + tail[:1])),
                          lead[0][0], height - inner.top))
            bridges.append(_clean(lead + tail[:1]))         # the part between the rings; the rings are obstacles themselves
        if len(paths) < len(crosses):
            if failure is None or parts < failure[0]:
                failure = (parts, (cross.name, 'outer'), 'length of the outer edge')
            continue
        bridges = [[line, _mirror(line)] for line in bridges]
        moving = []
        for cross, (path, across) in zip(crosses, bridges):
            lower, upper = crossing_metals[cross.name]
            moving.append((path_shape([lower], across, cross.over_width, clear([lower]), 'body bridge'),
                           path_shape([upper], path, cross.width, clear([upper]), 'underpass')))
        placed, result, cost, failed = [], {}, 0.0, None
        for index, cross in enumerate(crosses):
            path, before, middle, departure, arrival = paths[index]
            outer, inner = rings[cross.outer], rings[cross.inner]
            others = [s for k, pair in enumerate(moving) for s in pair if not (k == index and s is pair[1])]
            sites = []
            for end in ('outer', 'inner'):
                ring, pads = (outer, cross.pads[0]) if end == 'outer' else (inner, cross.pads[1])
                key = cross.outer if end == 'outer' else cross.inner
                line = path[::-1] if end == 'outer' else path
                total = _length(path)
                # arc position on ``line`` of the point where the wire is on the ring (departure / arrival corner)
                if end == 'outer':
                    on_ring = total - before
                    at_ring = departure
                else:
                    on_ring = before + middle
                    at_ring = min(arrival, inner.flat)
                base = on_ring - at_ring
                # Beyond every other bridge that passes over this ring's place, or its body metal would meet it.
                passed = _last_meeting(ring.points, [line for k, pair in enumerate(bridges) if k != index for line in pair])
                start = max(on_ring, base + ring.span[0], base + passed)
                stop = min(total, base + ring.span[1])
                site, missing, blocker = find_landing(line, start, stop, base, pads,
                    ring_shapes(key, pads.metals, 1 if end == 'outer' else -1) + others + placed + list(obstacles), clear(pads.metals), frame, grid,
                    diagonal=not straight_only, flat_end=base + ring.flat,
                    cut_width=max(cross.widest, ring.width, ring.mirror_width),
                    wire_widths=(cross.width, ring.width if end == 'outer' else ring.mirror_width))
                if site is None:
                    failed = (missing, (cross.name, end), blocker)
                    break
                placed.append(site.shape(clear(pads.metals)))
                cost += (site.t - at_ring) + site.cost
                sites.append((site, base))
            if failed:
                break
            (first, b0), (second, b1) = sites
            total = _length(path)
            line = part_of(path, total - (b0 + first.t), b1 + second.t, grid)
            line[0], line[-1] = list(first.point), list(second.point)
            result[cross.name] = (line, first, second, choice[index])
            cost += middle + (2 * cross.widest if departure < outer.top - choice[index] - 1e-6 else 0.0)
        if not failed and len(crosses) > 1:
            # Bridges of two X on one metal: parallel diagonals are apart by choice, radial pieces are checked here.
            for i, near in enumerate(gaps):
                for j in near:
                    if j < i:
                        continue
                    a, b = _clean(result[crosses[i].name][0]), _clean(result[crosses[j].name][0])
                    short = max(tightest - common.polygon_distance(common._stroke(a, u), common._stroke(b, v), limit=tightest)
                                for u, v in {(crosses[i].width, crosses[j].width), (crosses[i].over_width, crosses[j].over_width)})
                    if short > EPS + grid:
                        failed = (short, (crosses[j].name, 'bridges'), 'bridge of %s' % (crosses[i].name,))
        hopped = {}
        if not failed:
            for hop in hops:
                ring = rings[hop.ring]
                apart = min(o[1 if frame.sideways else 0] for o in hop.pads.options(frame.sideways)) / 2 + clear(hop.pads.metals) / 2
                site, missing, blocker = find_landing(ring.points, max(ring.span[0], hop.minimum, apart, _last_meeting(ring.points, [line for pair in bridges for line in pair])), ring.span[1], 0.0, hop.pads,
                    ring_shapes(hop.ring, hop.pads.metals, 0) + [s for pair in moving for s in pair] + placed + list(obstacles),
                    clear(hop.pads.metals), frame, grid, both_sides=True, diagonal=not straight_only, flat_end=ring.flat,
                    wire_widths=(hop.pads.width, min(ring.width, ring.mirror_width)))
                if site is None:
                    failed = (missing, (hop.name, 'hop'), blocker)
                    break
                placed.extend((site.shape(clear(hop.pads.metals)), site.shape(clear(hop.pads.metals), mirror=True)))
                hopped[hop.name] = site
                cost += 2 * site.t + 2 * site.cost
        if failed:
            if failure is None or failed[0] < failure[0]:
                failure = failed
            continue
        if best is None or cost < best[0] - 1e-6:
            best = (cost, result, hopped)
    if best is None:
        if failure is None:
            failure = (tightest, (crosses[0].name, 'bridges'), 'parallel bridges')
        plan.short, plan.where, plan.blocker = _r(failure[0]), failure[1], failure[2]
        return plan
    plan.ok, plan.cost = True, best[0]
    for cross in crosses:
        line, first, second, height = best[1][cross.name]
        plan.crosses[cross.name] = CrossPlan(cross, frame, line, first, second, height)
    for hop in hops:
        plan.hops[hop.name] = HopPlan(hop, frame, best[2][hop.name], rings[hop.ring])
    return plan


def clear_joint(ring, box, spacing, limit, at_least=0.0):
    """Arc position where a ring may be cut into two wires so that the far one stays ``spacing`` off ``box``.

    For a pad on the ring itself (a centre tap at the axis): the wire under the pad runs on to the returned
    position (off every turn's mitre) and the next polygon starts there.  None when there is no such place up to
    ``limit``.  ``box`` in local coordinates.
    """
    grid, width = ring.grid, ring.width
    turns, here = [], 0.0
    for i in range(1, len(ring.points) - 1):
        a, b, c = ring.points[i - 1:i + 2]
        here += math.hypot(b[0] - a[0], b[1] - a[1])
        angle = abs(math.atan2(common._cross(a, b, c), (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])))
        turns.append((here, width / 2 * math.tan(angle / 2) + 2 * grid))
    t = ring.snap(at_least)
    t = max(t, box[2] + spacing if box[2] + spacing < ring.flat else t)
    rect = common._rect(box)
    while t <= limit + 1e-9:
        jump = next((place + keep for place, keep in turns if abs(t - place) < keep - 1e-9), None)
        if jump is not None:
            t = ring.snap(jump + grid)
            continue
        short = spacing - common.polygon_distance(rect, common._stroke(ring.arc(t, ring.length), width), limit=spacing)
        if short <= EPS:
            return t
        t = ring.snap(t + max(short + grid, 2 * grid))
    return None


def smallest_that_fits(fits, start, limit, step, most=14):
    """Smallest checked value in (start, limit] for which ``fits(value)`` holds, on a ``step`` lattice; None if none.

    For error messages ("inner_diameter to at least ..."): doubles the increase, then bisects; the value returned
    was checked itself.  ``fits`` normally re-plans the window with the changed parameter; it is called ``most`` times
    at most, so an error message never takes long (the value may then be a little larger than necessary).
    """
    calls = []
    checked = lambda value: calls.append(value) or fits(value)
    delta, last = step, start
    while True:
        value = min(start + delta, limit)
        if checked(value):
            break
        if value >= limit or len(calls) >= most:
            return None
        last, delta = value, delta * 2
    low, high = last, value
    while high - low > step * 1.001 and len(calls) < most:
        middle = round((low + high) / 2 / step) * step
        if middle <= low or middle >= high:
            break
        if checked(middle):
            high = middle
        else:
            low = middle
    return _r(high)
