"""Lateral TAP leads (tap_lead 'lateral', and the fallback of tap_lead 'auto').

User sketch (2-turn differential inductor): the TAP leaves its contact
(the electrical midpoint, unchanged) along a short vertical stub to the
coil's horizontal axis, then runs along that axis out of the coil to both
sides; each end carries a pin of the same name (CTAP / PCT / SCT).

* Stub and lateral line are on the TAP metal; every candidate is screened
  against every shape already on that metal (crossover landings, hop, the
  other TAP, inner leads ...), against the ground link that
  postprocess_geometry draws later, and, when the ring is on the TAP metal,
  the line drops to the winding metal before the ring (as routed TAPs do).
* The line stays on the horizontal axis when it is free; otherwise it moves
  to the nearest free height y on the grid (coarse steps of width/4 locate
  the first free height, grid bisection then finds the nearest one; the line
  always spans -X..+X, so its left and right halves are mirror images).  The shift and what blocked the axis are
  reported (warning tap_lateral_offset, metrics.center_taps.<name>).
* Two lateral TAPs (PCT and SCT) never share a height: they sit at -d and +d
  (P below, S above), the smallest d for which both lines are free.
* The ends reach past the outermost turn by leg_length (as the legs do) and,
  with a ring, past the ring; pins have the same name and metal, mirrored,
  access_direction 'left' / 'right'.
"""
import math

import geometry as common
import leg_gaps


def _error(part, code, message, fields=None):
    return {'part': part, 'code': code, 'message': message, 'fields': fields or []}


def _nearest(free, blocked, found, grid):
    """Grid point nearest to ``blocked`` (not free) that is free, between it and ``found`` (free); bisection."""
    lo, hi = blocked, found
    while abs(hi - lo) > 1.5 * grid:
        middle = round(round((lo + hi) / 2 / grid) * grid, 9)
        if middle in (lo, hi):
            break
        if free(middle):
            hi = middle
        else:
            lo = middle
    return round(hi, 9)


def beyond_contact(line, point, width, wire, clear):
    """Outlines of a joined hop away from its contact.

    A TAP carried by a wire on the TAP metal touches that wire at its contact only: anywhere else the lead would run
    parallel to a part of the winding.  Returns the outlines of ``line`` (its centreline, ``wire`` wide) more than half
    a lead (``width``) and ``clear`` away from ``point``, measured along the wire."""
    best = None
    travelled = 0.0
    for a, b in zip(line, line[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length:
            t = max(0.0, min(length, ((point[0] - a[0]) * (b[0] - a[0]) + (point[1] - a[1]) * (b[1] - a[1])) / length))
            off = math.hypot(a[0] + t * (b[0] - a[0]) / length - point[0], a[1] + t * (b[1] - a[1]) / length - point[1])
            if best is None or off < best[0]:
                best = (off, travelled + t)
        travelled += length
    if best is None:
        return []
    out = []
    low, high = best[1] - width / 2 - clear, best[1] + width / 2 + clear
    travelled = 0.0
    for a, b in zip(line, line[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        for start, stop in ((travelled, min(travelled + length, low)), (max(travelled, high), travelled + length)):
            if stop - start > 1e-6:
                ends = [[a[0] + (b[0] - a[0]) * (t - travelled) / length, a[1] + (b[1] - a[1]) * (t - travelled) / length]
                        for t in (start, stop)]
                out.append(common._stroke(ends, wire))
        travelled += length
    return out


def place(builder, geometry, layers, technology, tap_layer, entries, margin, tolerance, virtual, required_spacing,
          pair_spacing=None):
    """Draw lateral leads and pins for ``entries``; returns {name: [shapes]} (empty on error).

    entries: [{'name', 'net', 'midpoint', 'width', 'own': [shapes of its stack / joined hop], 'far': outlines of the
    joined hop away from the contact (beyond_contact), which the lead must not touch}].
    Entries with ``whole_rings`` (coplanar ring sequences) also keep clear of the other TAP's contact landing, and
    their two contacts may lie on one side of the horizontal axis: a line at -d and one at +d would then cross a stub,
    so the inner contact takes the free height nearest the axis and the outer one the free height nearest itself.
    virtual: [(metals, [x0, y0, x1, y1])] ground shapes drawn later (TAP-metal ones).
    """
    grid = builder.grid
    p = builder.parameters
    if not entries:
        return {}
    width = max(entry['width'] for entry in entries)
    coil = 0.0
    for poly in geometry['polygons']:
        if poly.get('points') and poly.get('net') != 'GND':
            coil = max(coil, max(abs(x) for x, y in poly['points']))
    pgs, ring, linked = common.shielding_state(p)
    ring_on_tap = ring and layers.get('ring') == tap_layer
    outer = coil
    if ring:
        outer = max(outer, builder._ring_extent() + float(p.get('ring_width', 0)))
    end = builder.grid_ceil(max(coil + float(p.get('leg_length', 30)), outer + margin + width) if ring
                            else coil + float(p.get('leg_length', 30)))
    drop_pad = None
    drop_metals = set()
    reach = end
    if ring_on_tap:
        # The line cannot cross the ring on its own metal: drop to the winding metal before it.
        drop_pad = builder.landing_size(tap_layer, layers['body'], width)
        if drop_pad is None:
            return {}
        drop_metals = {metal for via in common._chain(technology, tap_layer, layers['body'])
                       for metal in (via['lower'], via['upper'])}
        reach = builder.grid_ceil(coil + margin + drop_pad[0] / 2)
        if reach + drop_pad[0] / 2 + margin > builder._ring_extent() - 1e-9:
            builder.errors.append(_error('tap', 'tap_lateral_blocked',
                'A lateral TAP lead on the ring metal must drop to the winding metal between the coil and the ring, '
                'but there is no room; increase ring_extent or choose another TAP metal.', ['ring_extent', 'tap']))
            return {}

    own_ids = {id(shape) for entry in entries for shape in entry['own']}
    obstacles = []
    for poly in geometry['polygons']:
        if not poly.get('points') or id(poly) in own_ids:
            continue
        if poly['layer'] == tap_layer or (ring_on_tap and poly['layer'] in drop_metals | {layers['body']}):
            obstacles.append((poly, common._bbox(poly['points'])))

    def drawn(w):
        return 2 * leg_gaps.drawn_half(w, grid)

    def shapes_for(entry, y):
        """[(layer, points, width)] of one TAP's lateral lead at height y.

        The width is the one the grid path is drawn with (an odd number of grid steps draws one grid
        wider or narrower), so every check sees the conductor that will exist.
        """
        w = drawn(entry['width'])
        mx, my = entry['midpoint']
        out = []
        if abs(my - y) > grid / 2:
            out.append((tap_layer, [[mx, my], [mx, y]], w))
        out.append((tap_layer, [[-reach, y], [reach, y]], w))
        if ring_on_tap:
            for sign in (-1, 1):
                out.append((layers['body'], [[sign * reach, y], [sign * end, y]], w))
        return out

    def slots_beside_contact(entry, w):
        """Open y-intervals of a line that would leave a gap below the spacing to its own contact landing."""
        for poly in entry['own'] if entry.get('whole_rings') else ():
            if poly['layer'] == tap_layer and common._point_inside(entry['midpoint'], poly['points']):
                box = common._bbox(poly['points'])
                yield box[1] - w / 2 - margin, box[1] - w / 2
                yield box[3] + w / 2, box[3] + w / 2 + margin

    def conflicts(entry, y, others=()):
        found = []
        for layer, points, w in shapes_for(entry, y):
            stroke = common._stroke(points, w)
            box = common._bbox(stroke)
            for metals, area in virtual:
                # Exact PDK spacing (no grid tolerance): the nearest height is computed against it.
                if layer in metals and common.polygon_distance(stroke, common._rect(area)) + 1e-9 < \
                        required_spacing(layer, w):
                    found.append('ground link')
            for poly, pbox in obstacles:
                if layer == tap_layer and poly['layer'] != tap_layer:
                    continue
                if layer != tap_layer and poly['layer'] not in drop_metals | {layer}:
                    continue
                if pbox[0] > box[2] + margin or pbox[2] < box[0] - margin or \
                        pbox[1] > box[3] + margin or pbox[3] < box[1] - margin:
                    continue
                needed = required_spacing(poly['layer'], max(w, poly.get('width', 0)))
                if common.polygon_distance(stroke, poly['points']) + 1e-9 < needed:
                    found.append(poly.get('feature') or poly.get('part') or poly['layer'])
        for layer, points, w in shapes_for(entry, y) if entry.get('far') else ():
            if layer == tap_layer and any(common.polygon_distance(common._stroke(points, w), outline) + 1e-9 < margin
                                          for outline in entry['far']):
                found.append('its own hop')
        # The other lateral TAP: every shape of both leads (stubs and lines) at least lateral_tap_spacing
        # apart (the PDK spacing when no pair spacing applies).
        apart = max(margin, pair_spacing or 0.0)
        if entry.get('whole_rings'):
            # The other TAP's contact landing may be wider than its winding.
            for other_entry in entries:
                for poly in other_entry['own'] if other_entry is not entry else ():
                    if poly['layer'] == tap_layer and any(
                            common.polygon_distance(common._stroke(points, w), poly['points']) + 1e-9 < margin
                            for layer, points, w in shapes_for(entry, y) if layer == tap_layer):
                        found.append('the other TAP contact')
            # Its own hop's landings on the TAP metal, away from the contact: touching one would bypass a part of the ring.
            far = [poly for poly in entry['own'] if poly['layer'] == tap_layer and
                   not common._point_inside(entry['midpoint'], poly['points'])]
            for layer, points, w in shapes_for(entry, y):
                if layer == tap_layer and any(common.polygon_distance(common._stroke(points, w), poly['points']) + 1e-9 <
                                              margin for poly in far):
                    found.append('its own hop')
            # The line joins the landing of its own contact or keeps the spacing to it: no slot between the two.
            for low, high in slots_beside_contact(entry, drawn(entry['width'])):
                if low + 1e-9 < y < high - 1e-9:
                    found.append('its own contact')
        for other_entry, other_y in others:
            for unused_layer, a_points, a_w in shapes_for(entry, y):
                for unused_layer2, b_points, b_w in shapes_for(other_entry, other_y):
                    if common.polygon_distance(common._stroke(a_points, a_w), common._stroke(b_points, b_w)) + \
                            1e-9 < apart:
                        found.append('the other lateral TAP' if apart == margin else 'lateral_tap_spacing')
        return sorted(set(found))

    step = max(grid, builder.grid_ceil(width / 4))
    limit = coil * 0.75

    def blocked_intervals(w, *own):
        """Open y-intervals where a full-width line of width w would come too close to a TAP-metal shape.

        The line spans the whole coil in x, so its distance to a shape inside that span is the vertical gap
        to the shape's y-extent: each shape blocks (ymin - w/2 - spacing, ymax + w/2 + spacing).
        ``own``: the entries whose own hops and contacts count too.
        """
        out = []
        for entry in own:
            out.extend(slots_beside_contact(entry, w))
            for box in [common._bbox(outline) for outline in entry.get('far') or ()]:
                out.append((box[1] - w / 2 - margin, box[3] + w / 2 + margin))
        for poly, pbox in obstacles:
            if poly['layer'] != tap_layer or pbox[2] < -reach or pbox[0] > reach:
                continue
            needed = required_spacing(poly['layer'], max(w, poly.get('width', 0)))
            out.append((pbox[1] - w / 2 - needed, pbox[3] + w / 2 + needed))
        for metals, area in virtual:
            if tap_layer in metals and not (area[2] < -reach or area[0] > reach):
                needed = required_spacing(tap_layer, w)
                out.append((area[1] - w / 2 - needed, area[3] + w / 2 + needed))
        return out

    def free_points(intervals, low, high):
        """Grid points in [low, high] outside the intervals, nearest to 0 first: per free gap, its point nearest 0."""
        cuts = sorted((a, b) for a, b in intervals if b > low and a < high)
        gaps, start = [], low
        for a, b in cuts:
            # Open blocked intervals: a gap may be a single point (exactly the spacing on both sides).
            if a >= start - 1e-9:
                gaps.append((start, a))
            start = max(start, b)
        if start <= high:
            gaps.append((start, high))
        points = []
        for a, b in gaps:
            if a <= 0 <= b:
                point = 0.0
            elif a > 0:
                point = leg_gaps.grid_ceil(a, grid)
            else:
                point = -leg_gaps.grid_ceil(-b, grid)
            if a - 1e-9 <= point <= b + 1e-9:
                points.append(round(point, 9))
        return sorted(set(points), key=lambda y: (abs(y), -y))

    def coarse(free, start, signs):
        """Former coarse steps + grid bisection (only when the interval candidates all fail, e.g. stubs)."""
        k = 0
        while start + k * step <= limit:
            hits = [sign * (start + k * step) for sign in signs if free(sign * (start + k * step))]
            if hits:
                if k:
                    hits = [_nearest(free, (start + (k - 1) * step) * (1 if y > 0 else -1), y, grid) for y in hits]
                return min(hits, key=lambda y: (abs(y), -y))
            k += 1
        return None

    def apart_heights(d_min):
        """Two lines that are no mirror pair: the inner contact's nearest the axis, the other nearest the axis or, with
        both contacts on one side, nearest its own contact."""
        near, far = sorted(entries, key=lambda entry: abs(entry['midpoint'][1]))
        same_side = near['midpoint'][1] * far['midpoint'][1] > 0
        for one, two in ((near, far), (far, near)) if not same_side else ((near, far),):
            home = two['midpoint'][1] if same_side else 0.0
            tried = 0
            for y in free_points(blocked_intervals(drawn(one['width']), one), -limit, limit):
                if conflicts(one, y):
                    continue
                blocked = blocked_intervals(drawn(two['width']), two) + [(y - 2 * d_min, y + 2 * d_min)]
                for poly in one['own']:
                    if poly['layer'] == tap_layer:
                        box = common._bbox(poly['points'])
                        half = margin + drawn(two['width']) / 2
                        blocked.append((box[1] - half, box[3] + half))
                # The first lead's stub keeps the pair spacing, not only the PDK one.
                stub, half = sorted((one['midpoint'][1], y)), max(margin, pair_spacing or 0.0) + drawn(two['width']) / 2
                blocked.append((stub[0] - half, stub[1] + half))
                for height in free_points([(a - home, b - home) for a, b in blocked], -coil, coil):
                    other = round(height + home, 9)
                    if not conflicts(two, other, ((one, y),)):
                        return {one['name']: y, two['name']: other}
                tried += 1
                if tried == 4:
                    break
        return {}

    chosen = {}
    blocked_axis = {}
    ordered = sorted(entries, key=lambda entry: (entry['midpoint'][1], entry['name']))
    if len(ordered) == 1:
        entry = ordered[0]
        blocked_axis[entry['name']] = conflicts(entry, 0.0)
        free = lambda y: not conflicts(entry, y)
        found = next((y for y in free_points(blocked_intervals(drawn(entry['width']), entry), -limit, limit) if free(y)), None)
        if found is None:
            found = coarse(free, 0.0, (1, -1))
        if found is not None:
            chosen[entry['name']] = round(found, 9)
    else:
        first, second = ordered
        # Edge-to-edge distance of the two leads >= lateral_tap_spacing (default: the wider width, never below
        # the PDK spacing); the lines sit at -d and +d.  Either TAP may take either line: whether a stub
        # crosses the other line is decided on the drawn shapes, not assumed.
        gap = max(pair_spacing if pair_spacing is not None else width, margin - 2 * grid)
        d_min = builder.grid_ceil((gap + (drawn(first['width']) + drawn(second['width'])) / 2) / 2)

        def assignment(d):
            for low_entry, high_entry in ((first, second), (second, first)):
                if not conflicts(low_entry, -d) and not conflicts(high_entry, d, ((low_entry, -d),)):
                    return {low_entry['name']: -d, high_entry['name']: d}
            return None
        both = blocked_intervals(max(drawn(first['width']), drawn(second['width'])), first, second)
        mirrored = both + [(-b, -a) for a, b in both]
        candidates = [d for d in free_points(mirrored, d_min, limit) if d >= d_min - 1e-9]
        same_side = first.get('whole_rings') and first['midpoint'][1] * second['midpoint'][1] > 0
        if same_side:
            chosen = apart_heights(d_min)
            candidates = []
        for d in candidates:
            chosen = assignment(d) or {}
            if chosen:
                break
        if not chosen and first.get('whole_rings') and not same_side:
            chosen = apart_heights(d_min)
        if not chosen and not same_side:
            d = coarse(lambda value: assignment(abs(value)) is not None, d_min, (1,))
            chosen = assignment(abs(d)) or {} if d is not None else {}
        for entry in ordered:
            blocked_axis.setdefault(entry['name'], ['the other lateral TAP (two TAPs never share the axis)'])
    if len(chosen) != len(ordered):
        builder.errors.append(_error('tap', 'tap_lateral_blocked',
            'No free height near the horizontal axis for a lateral TAP lead of %s on %s (axis blocked by %s).' % (
                ', '.join(entry['name'] for entry in ordered), tap_layer,
                ', '.join(sorted({item for items in blocked_axis.values() for item in items})) or 'nothing'),
            ['tap', 'tap_lead', 'inner_diameter']))
        return {}

    # Two leads that drop to the winding metal side by side: landings higher than the leads and too close to each other
    # move apart, flush with their leads; the leads and the pins stay.
    aside = {}
    if ring_on_tap and len(ordered) == 2:
        low, high = sorted(ordered, key=lambda entry: chosen[entry['name']])
        needed = max(required_spacing(metal, max(max(drop_pad), width)) for metal in drop_metals)
        if chosen[high['name']] - chosen[low['name']] - drop_pad[1] + 1.5 * grid < needed:
            for sign, entry in ((-1, low), (1, high)):
                aside[entry['name']] = sign * builder.grid_ceil(max(0.0, drop_pad[1] - drawn(entry['width'])) / 2)
    created = {}
    for entry in ordered:
        name, net, w, y = entry['name'], entry['net'], entry['width'], chosen[entry['name']]
        before = len(geometry['polygons'])
        for layer, points, unused_w in shapes_for(entry, y):
            builder.add_path(points, w, layer, 'tap', net, feature='tap_lateral', terminal_route=name, tap_terminal=name)
        if ring_on_tap:
            for sign in (-1, 1):
                builder.add_via_stack([sign * reach, y + aside.get(name, 0.0)], tap_layer, layers['body'], w, 'tap', net)
        created[name] = geometry['polygons'][before:]
        for shape in created[name]:
            if not shape.get('landing'):
                shape['tap_terminal'] = name      # lead landings stay untagged (only contact stacks carry it)
        pin_layer = layers['body'] if ring_on_tap else tap_layer
        half = leg_gaps.pin_half(w, grid, leg_gaps.legacy_quantization(p))
        depth = min(w, 5.0)
        for sign, direction in ((-1, 'left'), (1, 'right')):
            x_outer, x_inner = sign * end, sign * (end - depth)
            geometry['ports'].append({'name': name, 'layer': pin_layer, 'net': net, 'part': 'tap', 'kind': 'tap',
                                      'winding': net, 'endpoint': 'center', 'access_direction': direction,
                                      'lateral': True,
                                      'bbox': [[builder.snap(min(x_outer, x_inner)), builder.snap(y - half)],
                                               [builder.snap(max(x_outer, x_inner)), builder.snap(y + half)]]})
        if abs(y) > grid / 2:
            builder.warnings.append(_error('tap', 'tap_lateral_offset',
                'The lateral lead of %s runs %.3f um %s the horizontal axis (axis blocked by %s); left and right '
                'halves stay mirror images.' % (name, abs(y), 'above' if y > 0 else 'below',
                                                ', '.join(blocked_axis.get(name) or ['nothing'])),
                ['tap_lead', 'tap']))
        record = entry.get('record') or {}
        metrics = geometry['metrics'].setdefault('center_taps', {}).setdefault(name, {})
        metrics.update(record)
        metrics.update(winding=net, midpoint=entry['midpoint'], tap_lead='lateral', lateral_y=y,
                       lateral_offset=y, lateral_blocked_by=blocked_axis.get(name) or [], lateral_reach=end,
                       route_layer=tap_layer, pin_layer=pin_layer, exit_x=None, access_direction=['left', 'right'])
    return created
