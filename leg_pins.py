"""Leg pin layouts: several named pins along each terminal leg.

Every generated model ends its signal (and TAP) leads in a *leg*: a lead path
whose free end carries the model's default pin (P1, S2, L1, CTAP, ...).  A
leg-pin layout replaces those default pins with user pins placed along the
legs:

    design['leg_pins'] = {
        'P1': [{'name': 'pin_1', 'ratio': 0.0, 'length': 1.0},
               {'name': 'pin_1b', 'ratio': 0.4, 'length': 1.0}],
        'P2': [{'name': 'pin_2', 'ratio': 0.0, 'length': 1.0}],
        'S1': [],                      # explicit: no pin on this leg
    }

* The key is the leg id, i.e. the name of the leg's default pin.
* ``ratio`` is the distance from the leg's free end to the pin's end-side edge,
  divided by the leg length.  When a sweep changes the leg length, every pin
  keeps its relative position, so pin spacings scale with the leg.
* ``length`` is the pin length along the leg in um; the width is the leg width.
* Instead of ``ratio`` a pin may give its absolute position (one of the three):

  - ``from_root_um``: distance in um along the leg centreline from the leg
    *root* (where the leg leaves the coil, the first centreline point) to the
    pin *centre*.  It does not scale with the leg length, so a longer leg
    (sweep or extension) keeps the pin at the same physical point.
  - ``at``: ``[x, y]`` in um, the pin centre in the design's own frame.  The
    point must lie on the leg metal (at most half the leg width from the
    centreline); the pin is centred on its projection onto the centreline.

  A position past the free end is the error ``leg_pin_beyond_leg``; it carries
  ``required_extension_um`` so a caller may lengthen the leg
  (``flux_api.generate(..., extend_legs=True)``) instead.
* A leg missing from the layout keeps its default pin (for example a TAP leg
  that appears only after the TAP is enabled).  An empty list removes it.

A layout identical to the default pins is ignored, so default designs keep the
built-in winding/endpoint pairs used for L/Q/k.  Custom pins carry no
winding/endpoint; metrics on them need explicit pin assignments
(see ``emx_search.metric_key``).
"""
import contextlib
import copy
import threading
import math
import re

NAME = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,79}$')
DEFAULT_LENGTH = 1.0
LEG_PARTS = ('legs', 'tap')
SHIELD_PARTS = ('pgs', 'ring', 'ground_route')
MAX_PINS_PER_LEG = 32
POSITION_KEYS = ('ratio', 'from_root_um', 'at')
# How the outside world connects to the pin (EMX port type).  None: the former behaviour (a one-direction
# pin facing the free end; EMX snaps its label to the nearest edge).  'bottom': a landing from below (a via
# stack of the Active side): a four-direction pin, an EMX internal port of the pin's size on the conductor
# bottom.  'edge': a connection through the leg's end cross-section: only at the free end.
# Two or more pins without a contact inside one leg are taken as 'bottom' (``settle_contacts``): as edge ports they
# would share the same side of the leg, which EMX refuses.
CONTACTS = (None, 'bottom', 'edge')
_EPS = 1e-9


def _error(part, code, message, fields=None):
    return {'part': part, 'code': code, 'message': message, 'fields': fields or ['leg_pins']}


def _inside(point, box, tolerance):
    return (box[0][0] - tolerance <= point[0] <= box[1][0] + tolerance and
            box[0][1] - tolerance <= point[1] <= box[1][1] + tolerance)


def _length(points):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:]))


def _final_run(line):
    """The last straight run of an oriented centerline (collinear tail)."""
    end = line[-1]
    tail = [line[-2], end]
    for point in reversed(line[:-2]):
        a, b = tail[0], tail[1]
        if abs((b[0] - a[0]) * (a[1] - point[1]) - (b[1] - a[1]) * (a[0] - point[0])) > 1e-9:
            break
        tail.insert(0, point)
    return tail


def _is_leg_port(port):
    # Lateral TAP pins (two same-name pins at the ends of one lead) stay where they are drawn.
    return (port.get('kind', 'signal') in ('signal', 'tap') and port.get('net') != 'GND' and not port.get('lateral') and
            port.get('part', 'legs') in LEG_PARTS and isinstance(port.get('bbox'), list))


def legs(geometry, grid=0.001):
    """Return the terminal legs of a generated geometry, in port order.

    Each leg is ``{id, layer, net, width, kind, part, centerline, length,
    default_port}``; ``centerline`` is oriented so its last point is the free
    end that carries the default pin.
    """
    tolerance = max(2 * grid, 1e-6)
    result, used = [], set()
    polygons = [poly for poly in geometry.get('polygons', [])
                if poly.get('part') not in SHIELD_PARTS and len(poly.get('centerline') or []) >= 2]
    for port in geometry.get('ports', []):
        if not _is_leg_port(port) or port.get('custom_leg_pin'):
            continue
        best = None
        for poly in polygons:
            if poly.get('layer') != port.get('layer'):
                continue
            line = [list(map(float, point)) for point in poly['centerline']]
            # Legs on different metals may share an XY centreline.
            key = (poly.get('layer'), tuple(map(tuple, line)))
            if key in used:
                continue
            if _inside(line[-1], port['bbox'], tolerance):
                oriented = line
            elif _inside(line[0], port['bbox'], tolerance):
                oriented = line[::-1]
            else:
                continue
            if poly.get('part') not in LEG_PARTS:
                # A winding or bridge path that ends in the pin: only its final
                # straight run is the leg.
                oriented = _final_run(oriented)
            rank = (poly.get('part') in LEG_PARTS, _length(oriented))
            if best is None or rank > best[3]:
                best = (key, oriented, poly, rank)
        if best is None:
            continue
        key, line, poly, _rank = best
        used.add(key)
        result.append(dict(id=port['name'], layer=port['layer'], net=port.get('net', poly.get('net')),
                           width=float(poly.get('width') or (port['bbox'][1][0] - port['bbox'][0][0])),
                           kind=port.get('kind', 'signal'), part=port.get('part', 'legs'),
                           centerline=line, length=_length(line), default_port=copy.deepcopy(port)))
    return result


def default_layout(geometry, grid=0.001):
    """The layout equivalent to the generated default pins (one per leg)."""
    layout = {}
    for leg in legs(geometry, grid):
        box = leg['default_port']['bbox']
        a, b = leg['centerline'][-2], leg['centerline'][-1]
        horizontal = abs(b[0] - a[0]) > abs(b[1] - a[1])
        length = abs(box[1][0] - box[0][0]) if horizontal else abs(box[1][1] - box[0][1])
        layout[leg['id']] = [dict(name=leg['id'], ratio=0.0, length=round(length, 6))]
    return layout


def normalize_layout(layout):
    """Validate the stored structure; returns a clean copy or None."""
    if layout is None:
        return None
    if not isinstance(layout, dict):
        raise ValueError('leg_pins must be an object keyed by leg.')
    clean = {}
    for leg, pins in layout.items():
        if not isinstance(leg, str) or not NAME.fullmatch(leg):
            raise ValueError('Leg ids must be pin-style names.')
        if not isinstance(pins, list) or len(pins) > MAX_PINS_PER_LEG:
            raise ValueError('Leg %s needs a list of at most %d pins.' % (leg, MAX_PINS_PER_LEG))
        rows = []
        for pin in pins:
            if not isinstance(pin, dict):
                raise ValueError('Each leg pin must be an object.')
            name = pin.get('name')
            if not isinstance(name, str) or not NAME.fullmatch(name):
                raise ValueError('Pin names start with a letter and use letters, digits and underscores (%r).' % (name,))
            modes = [key for key in POSITION_KEYS if pin.get(key) is not None]
            if len(modes) > 1:
                raise ValueError('Pin %s gives its position twice (%s); use one of ratio, from_root_um, at.'
                                 % (name, ', '.join(modes)))
            mode = modes[0] if modes else 'ratio'
            contact = pin.get('contact')
            if contact not in CONTACTS:
                raise ValueError('Pin %s: contact must be one of %s.' % (name, ', '.join(str(c) for c in CONTACTS)))
            try:
                length = float(pin.get('length', DEFAULT_LENGTH))
            except (TypeError, ValueError):
                raise ValueError('Pin %s needs a numeric length.' % name)
            if isinstance(pin.get('length'), bool) or not math.isfinite(length) or length <= 0:
                raise ValueError('Pin %s needs a positive length.' % name)
            if mode == 'ratio':
                try:
                    ratio = float(pin.get('ratio', 0.0))
                except (TypeError, ValueError):
                    raise ValueError('Pin %s needs numeric ratio and length.' % name)
                if isinstance(pin.get('ratio'), bool) or not math.isfinite(ratio) or not 0 <= ratio <= 1:
                    raise ValueError('Pin %s needs 0 <= ratio <= 1 and a positive length.' % name)
                rows.append(dict(name=name, ratio=ratio, length=length))
            elif mode == 'from_root_um':
                value = pin['from_root_um']
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise ValueError('Pin %s needs from_root_um >= 0 (um from the leg root to the pin centre).' % name)
                rows.append(dict(name=name, from_root_um=float(value), length=length))
            else:
                value = pin['at']
                if (not isinstance(value, (list, tuple)) or len(value) != 2 or
                        any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)):
                    raise ValueError('Pin %s needs at = [x, y] in um (the pin centre).' % name)
                rows.append(dict(name=name, at=[float(value[0]), float(value[1])], length=length))
            if contact is not None:
                rows[-1]['contact'] = contact
        clean[leg] = rows
    return clean


def is_default(layout, geometry, grid=0.001):
    if not layout:
        return True
    default = default_layout(geometry, grid)
    for leg, pins in layout.items():
        expected = default.get(leg)
        if expected is None or len(pins) != len(expected):
            return False
        for pin, reference in zip(pins, expected):
            if 'ratio' not in pin:
                return False
            if pin['name'] != reference['name'] or abs(pin['ratio']) > 1e-9 or abs(pin['length'] - reference['length']) > 1e-6:
                return False
    return True


def _segments_from_end(line):
    """Segments walked from the free end: (start_distance, end_distance, a, b)."""
    reverse = line[::-1]
    rows, walked = [], 0.0
    for a, b in zip(reverse, reverse[1:]):
        span = math.hypot(b[0] - a[0], b[1] - a[1])
        if span > _EPS:
            rows.append((walked, walked + span, a, b))
        walked += span
    return rows


def _snap(value, grid):
    return round(round(value / grid) * grid, 9)


def project(leg, point):
    """Distance from the leg root of the centreline point nearest ``point``.

    Returns ``(distance_from_root, offset, beyond)``: ``offset`` is the
    distance of ``point`` from the centreline; ``beyond`` > 0 when the point
    lies past the free end on the extension of the final straight run (then
    ``distance_from_root`` = leg length + beyond and ``offset`` is measured from
    that extension).
    """
    line = leg['centerline']
    best, walked = None, 0.0
    for a, b in zip(line, line[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        span = math.hypot(dx, dy)
        if span <= _EPS:
            continue
        t = max(0.0, min(span, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / span))
        x, y = a[0] + dx * t / span, a[1] + dy * t / span
        offset = math.hypot(point[0] - x, point[1] - y)
        if best is None or offset < best[1] - 1e-9:
            best = (walked + t, offset, 0.0)
        walked += span
    a, b = line[-2], line[-1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    span = math.hypot(dx, dy)
    if span > _EPS:
        t = ((point[0] - b[0]) * dx + (point[1] - b[1]) * dy) / span
        if t > _EPS:
            x, y = b[0] + dx * t / span, b[1] + dy * t / span
            offset = math.hypot(point[0] - x, point[1] - y)
            if best is None or offset < best[1] - 1e-9:
                best = (walked + t, offset, t)
    return best


def _grid_up(value, grid):
    return round(math.ceil(value / grid - 1e-6) * grid, 9)


def place(leg, pin, grid=0.001):
    """Physical placement of one pin on one leg.

    Returns ``(port, problem)``; ``problem`` is an error dict or None.  A
    ``ratio`` pin starts ``ratio * leg length`` from the free end and is pushed
    back inside the leg; a ``from_root_um`` / ``at`` pin is centred at its exact
    distance from the leg root and is never moved (``leg_pin_beyond_leg`` with
    ``required_extension_um`` when it lies past the free end).  Every pin is
    kept within one straight segment.
    """
    length = pin['length']
    total = leg['length']
    if length > total + _EPS:
        return None, _error('legs', 'leg_pin_too_long', 'Pin %s (%.4g um) is longer than leg %s (%.4g um).'
                            % (pin['name'], length, leg['id'], total))
    mode = next((key for key in POSITION_KEYS if pin.get(key) is not None), 'ratio')
    from_root = None
    if mode == 'ratio':
        # Only the leg end clamps the pin (a pin at the end stays at the end); a pin
        # is never moved silently, so its stored ratio is its real position.
        start = min(max(0.0, pin['ratio'] * total), total - length)
    else:
        if mode == 'at':
            from_root, offset, beyond = project(leg, pin['at'])
            if offset > leg['width'] / 2 + max(grid, 1e-6):
                return None, _error('legs', 'leg_pin_off_leg', 'Pin %s at (%.4f, %.4f) is %.4g um from the centreline of leg %s '
                                    '(half width %.4g um); put it on the leg metal.'
                                    % (pin['name'], pin['at'][0], pin['at'][1], offset, leg['id'], leg['width'] / 2))
        else:
            from_root = pin['from_root_um']
        if from_root - length / 2 < -_EPS:
            return None, _error('legs', 'leg_pin_before_root', 'Pin %s (centre %.4g um from the root of leg %s, %.4g um long) '
                                'reaches into the coil; move it at least %.4g um from the root.'
                                % (pin['name'], from_root, leg['id'], length, length / 2))
        start = total - from_root - length / 2
        if start < -_EPS:
            need = _grid_up(-start, grid)
            problem = _error('legs', 'leg_pin_beyond_leg', 'Pin %s (centre %.4g um from the root) lies past the free end of leg %s '
                             '(%.4g um long); the leg needs %.4g um more.' % (pin['name'], from_root, leg['id'], total, need))
            problem.update(leg=leg['id'], pin=pin['name'], required_extension_um=need, leg_length_um=round(total, 9))
            return None, problem
        start = max(0.0, start)
    segments = _segments_from_end(leg['centerline'])
    chosen = next((row for row in segments if row[0] - _EPS <= start < row[1] - _EPS), segments[-1])
    s0, s1, a, b = chosen
    if start + length > s1 + 1e-6:
        return None, _error('legs', 'leg_pin_segment', 'Pin %s (%.4g-%.4g um from the free end) crosses a bend of leg %s; move or shorten it.'
                            % (pin['name'], start, start + length, leg['id']))
    dx, dy = b[0] - a[0], b[1] - a[1]
    span = math.hypot(dx, dy)
    ux, uy = dx / span, dy / span
    if abs(ux) > _EPS and abs(uy) > _EPS:
        return None, _error('legs', 'leg_pin_diagonal', 'Pin %s lies on a diagonal section of leg %s; move it to a straight vertical or horizontal section.'
                            % (pin['name'], leg['id']))
    p0 = [a[0] + ux * (start - s0), a[1] + uy * (start - s0)]
    p1 = [p0[0] + ux * length, p0[1] + uy * length]
    half = leg['width'] / 2
    if abs(ux) > _EPS:
        box = [[min(p0[0], p1[0]), p0[1] - half], [max(p0[0], p1[0]), p0[1] + half]]
    else:
        box = [[p0[0] - half, min(p0[1], p1[1])], [p0[0] + half, max(p0[1], p1[1])]]
    box = [[_snap(box[0][0], grid), _snap(box[0][1], grid)], [_snap(box[1][0], grid), _snap(box[1][1], grid)]]
    if box[1][0] - box[0][0] <= _EPS or box[1][1] - box[0][1] <= _EPS:
        return None, _error('legs', 'leg_pin_grid', 'Pin %s collapses on the drawing grid.' % pin['name'])
    # Access faces the free end of the leg (the direction walked away from).
    direction = ('left' if ux > 0 else 'right') if abs(ux) > _EPS else ('bottom' if uy > 0 else 'top')
    default = leg['default_port']
    own_name = pin['name'] == leg['id']
    # A pin keeping its leg's default name keeps the default winding role, so
    # the built-in L/Q/k pairs still apply; any other pin is role-free.
    contact = pin.get('contact')
    if contact == 'edge' and start > _EPS:
        return None, _error('legs', 'leg_pin_edge_contact', 'Pin %s has an edge contact but lies %.4g um from the free end of leg %s; '
                            'an edge port needs the leg end (or use contact bottom).' % (pin['name'], start, leg['id']))
    if contact == 'bottom':
        direction = 'internal'
    port = dict(name=pin['name'], layer=leg['layer'], bbox=box, net=leg['net'], part=leg['part'],
                kind='tap' if leg['kind'] == 'tap' else 'signal',
                winding=default.get('winding') if own_name else None,
                endpoint=default.get('endpoint') if own_name else None,
                access_direction=direction, leg=leg['id'],
                leg_ratio=pin['ratio'] if mode == 'ratio' else round(start / total, 9),
                leg_distance=round(start, 9), custom_leg_pin=True)
    if mode != 'ratio':
        port.update(position_mode=mode, leg_from_root=round(from_root, 9))
    if contact is not None:
        port.update(contact=contact, emx_contact=contact)
    return port, None


_settling = threading.local()


@contextlib.contextmanager
def contacts_as_given():
    """No ``settle_contacts`` in this thread: an assembly states its contacts, and stored ones keep their geometry."""
    before, _settling.off = getattr(_settling, 'off', False), True
    try:
        yield
    finally:
        _settling.off = before


def settle_contacts(ports):
    """Pins without a contact that lie inside a leg, two or more names on it: EMX snaps each to the side of the leg,
    and refuses two ports on one edge.  They become landings from below.  A name holds one kind of contact, so its
    other pins follow.  One such pin alone keeps the former behaviour.  Changes ``ports``; returns the names."""
    inside = {}
    for port in ports:
        if port.get('contact') is None and port['leg_distance'] > _EPS:
            inside.setdefault(port['leg'], set()).add(port['name'])
    names = {name for found in inside.values() if len(found) > 1 for name in found}
    for port in ports:
        if port['name'] in names and port.get('contact') is None:
            port.update(contact='bottom', emx_contact='bottom', access_direction='internal')
    return sorted(names)


def apply_layout(result, layout, grid=0.001):
    """Replace default leg pins by the layout's pins; returns ``result``.

    Errors (unknown leg, overlapping pins, pins that do not fit, a name reused
    across windings/TAP or taken from another leg's default) block the layout.
    A name repeated on legs of the same winding only warns: EMX and OA treat
    same-named pins as one terminal with several pin figures.
    """
    if not isinstance(result, dict) or not isinstance(result.get('geometry'), dict):
        return result
    try:
        layout = normalize_layout(layout)
    except ValueError as exc:
        result.setdefault('errors', []).append(_error('legs', 'leg_pin_layout', str(exc)))
        result['ok'] = False
        return result
    geometry = result['geometry']
    if not layout or not geometry.get('ports') or is_default(layout, geometry, grid):
        return result
    found = {leg['id']: leg for leg in legs(geometry, grid)}
    errors, warnings = [], []
    for leg in layout:
        if leg not in found:
            errors.append(_error('legs', 'leg_pin_unknown_leg', 'Leg %s does not exist in this layout (available: %s).'
                                 % (leg, ', '.join(found) or 'none')))
    ports, placed = [], []
    replaced = set()
    for leg_id, leg in found.items():
        if leg_id not in layout:
            continue
        replaced.add(leg_id)
        for pin in layout[leg_id]:
            port, problem = place(leg, pin, grid)
            if problem:
                errors.append(problem)
                continue
            placed.append(port)
    for problem in overlaps(placed):
        errors.append(problem)
    names = [port['name'] for port in placed]
    reserved = {port['name'] for port in geometry['ports'] if not (_is_leg_port(port) and port['name'] in replaced)}
    for name in sorted(set(names)):
        count = names.count(name)
        if name in reserved:
            errors.append(_error('legs', 'leg_pin_reserved_name', 'Pin name %s is already used by another pin of this layout.' % name))
        elif count > 1:
            warnings.append(_error('legs', 'leg_pin_duplicate_name',
                                   'Pin name %s is used %d times; EMX treats same-named pins as one shorted terminal.' % (name, count)))
    for port in placed:
        if port['name'] in found and port['leg'] != port['name']:
            errors.append(_error('legs', 'leg_pin_foreign_default', 'Pin name %s is the default name of leg %s; use it only on that leg.'
                                 % (port['name'], port['name'])))
    nets = {}
    for port in placed:
        nets.setdefault(port['name'], set()).add(port['net'])
    for name, values in sorted(nets.items()):
        if len(values) > 1:
            errors.append(_error('legs', 'leg_pin_net_conflict', 'Pin name %s is used on legs of different windings (%s); one terminal cannot join separate nets.'
                                 % (name, ', '.join(sorted(map(str, values))))))
    kinds = {}
    for port in placed:
        kinds.setdefault(port['name'], set()).add(port['kind'])
    for name, values in kinds.items():
        if len(values) > 1:
            errors.append(_error('legs', 'leg_pin_kind_conflict', 'Pin name %s is used on both a signal leg and a TAP leg.' % name))
    if errors:
        result.setdefault('errors', []).extend(errors)
        result['ok'] = False
        return result
    for port in geometry['ports']:
        if _is_leg_port(port) and port['name'] in replaced:
            continue
        ports.append(port)
    if not getattr(_settling, 'off', False):
        settle_contacts(placed)
    # Keep leg order stable: custom leg pins first, in leg order, then the rest.
    geometry['ports'] = placed + ports
    geometry.setdefault('metrics', {})['leg_pins'] = dict(
        custom=True, legs={leg_id: round(leg['length'], 9) for leg_id, leg in found.items()},
        pins=[dict(name=p['name'], leg=p['leg'], distance=p['leg_distance'],
                   **({'from_root': p['leg_from_root'], 'mode': p['position_mode']} if 'position_mode' in p else {}))
              for p in placed])
    result.setdefault('warnings', []).extend(warning for warning in warnings if warning not in result['warnings'])
    return result


def overlaps(ports, allow_same_terminal=False):
    """Errors for pins whose snapped rectangles overlap on the same layer."""
    problems = []
    for i, a in enumerate(ports):
        for b in ports[:i]:
            if a['layer'] != b['layer']:
                continue
            if allow_same_terminal and all(a.get(key) == b.get(key) for key in ('name', 'leg', 'net', 'contact')):
                continue
            (ax0, ay0), (ax1, ay1) = a['bbox']
            (bx0, by0), (bx1, by1) = b['bbox']
            if min(ax1, bx1) - max(ax0, bx0) > 1e-9 and min(ay1, by1) - max(ay0, by0) > 1e-9:
                where = a['leg'] if a.get('leg') == b.get('leg') else '%s/%s' % (b.get('leg'), a.get('leg'))
                problems.append(_error('legs', 'leg_pin_overlap', 'Pins %s and %s overlap on leg %s.' % (b['name'], a['name'], where)))
    return problems


def requires_pin_mapping(layout):
    """True when pins differ in name or count from one default-named pin per leg.

    Then the built-in winding pairs no longer describe the terminals, and every
    EMX objective/constraint must name its pins explicitly.
    """
    for leg, pins in (layout or {}).items():
        if len(pins) != 1 or pins[0].get('name') != leg:
            return True
    return False


def signal_pin_names(geometry):
    """Distinct non-ground pin names, in order."""
    names = []
    for port in geometry.get('ports', []):
        if port.get('net') != 'GND' and port.get('kind', 'signal') != 'ground' and port['name'] not in names:
            names.append(port['name'])
    return names


def layout_pin_names(layout, default_names=()):
    """Pin names implied by a stored layout plus legs it does not mention."""
    names = []
    layout = layout or {}
    for leg in default_names:
        pins = layout.get(leg)
        for name in ([leg] if pins is None else [pin['name'] for pin in pins]):
            if name not in names:
                names.append(name)
    for leg, pins in layout.items():
        if leg in default_names:
            continue
        for pin in pins:
            if pin['name'] not in names:
                names.append(pin['name'])
    return names


def as_ratio(leg, pin, grid=0.001):
    """The ratio form of a pin (any position mode) on this leg, or None if it does not fit."""
    if 'ratio' in pin:
        return dict(pin)
    port, problem = place(leg, pin, grid)
    if problem:
        return None
    out = dict(name=pin['name'], ratio=round(min(1.0, port['leg_distance'] / leg['length']), 9), length=pin['length'])
    if pin.get('contact') is not None:
        out['contact'] = pin['contact']
    return out


def extension_requests(errors):
    """``{leg: um}`` the legs must grow by, from ``leg_pin_beyond_leg`` errors (largest per leg)."""
    need = {}
    for error in errors or []:
        if error.get('code') == 'leg_pin_beyond_leg' and error.get('leg'):
            need[error['leg']] = max(need.get(error['leg'], 0.0), float(error['required_extension_um']))
    return need
