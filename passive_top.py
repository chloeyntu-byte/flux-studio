"""Passive_TOP assembly: several Flux magnetics in one cell, one multi-port EMX.

    import flux_api
    out = flux_api.generate_assembly(assembly, technology)
    out['pins']            # every pin of the cell, globally unique names, in EMX port order
    out['instances']       # per magnetic: transform, geometry hash, legs (TOP frame), pins

``assembly`` (schema ``flux.assembly.v1``)::

    {"cell": "PASSIVE_DUT",
     "instances": [
        {"name": "IND_TANK", "design": {...Flux design, leg_pins...},
         "origin": [0, 0], "orientation": "R0",          # R0 R90 R180 R270 MX MY MXR90 MYR90
         "leg_pins": {"L1": [{"name": "TANK_P__B0", "at_top": [x, y]}, ...]},   # optional
         "extend_legs": false},
        ...],
     "ring": {"outer": [[x0, y0], [x1, y1]], "width": 10, "layer": "M9",   # optional ("inner" instead of "outer";
              "pin": "GND_RING"},                                           #  "layers": [...] for several metals)
     "options": {"pgs_ground": "ring", "pgs_pins": "merged", "reference": "fixed",
                 "check_spacing": true},
     "constraints": "contract"}                              # or {leg_layers, leg_shadow_layers, ...}

* ``design`` is an ordinary Flux design (``flux_api.generate``).  Its own ``leg_pins``
  are in the design frame; ``leg_pins`` of the instance (same structure) replace
  them per leg and may give pins at TOP coordinates with ``at_top``.
* The cell is the TOP frame of Passive_TOP: an instance point p is drawn at
  ``origin + M(orientation) p`` (Cadence orientation names).
* Nets become ``<instance>_<net>``; pin names stay as given and must be unique
  over the cell (the same name inside one instance is one terminal, as in
  ``leg_pins``).  The default ``GND_PGS`` pin is renamed ``PGS_GND`` (``pgs_pins:
  merged``, default: one terminal tied to the ring / VSS in the TOP)
  or ``<instance>__PGS_GND`` (``per_instance``).
* ``constraints``: ``leg_layers`` (signal legs only on these),
  ``leg_shadow_layers`` (Passive draws nothing on these inside a leg footprint:
  Active's), ``keepouts`` (Active structures ``[{layer, bbox, name}]``, no
  Passive shape may overlap), ``passive_areas`` (declared Passive areas, e.g. a
  leg widening; must not overlap a keep-out; any other Passive metal in a leg
  footprint must lie in one), ``min_leg_width`` (``[{magnet, leg, min_width_um}]``).
  ``"contract"`` = the layer groups the technology file declares in ``contract_constraints``
  (example: examples/generic_technology.json).  ``at_top`` connection points are
  fixed: a pin not drawn exactly there is ``assembly_pin_moved``; a leg is only
  lengthened at its free end, beyond the farthest point.
* ``rings`` (or one ``ring`` of role gnd) are the TOP context rings (the layout generator
  owns them): role ``gnd`` (ground ring) and ``vdd_ac_ground`` (supply ring, a
  second AC ground), each its own conductor (no vias between them) and ground
  pin (GND_RING / VDD_RING, or one with ``ring_pins: merged``), fixed to 0, never
  driven.  Flux's per-design ring
  stays available but is redundant inside an assembly ring (warning).
* ``pgs_ground``: ``ring`` (default) -- every PGS pin is a fixed ground pin of the
  EMX run, i.e. tied to the ring / reference node (no route drawn); ``port`` --
  PGS pins are driven ports of the nport, connected in the TOP.
* ``reference``: ``fixed`` (default) -- ``fixed_ground_pins``: the ring and grounded
  PGS are fixed to zero together with the proc stack-bottom reference, every
  single-ended port is referenced to that node; ``local`` -- ``local_returns``,
  each port's negative terminal is the ring pin (needs a ring).  Without a ring
  the stack-bottom reference is used and recorded in the metadata.
"""
import copy
import hashlib
from pathlib import Path
import json
import math
import os
import re
import shlex
from _vendor.vco_shared import vcoif

import geometry as geo
import jobfiles
import leg_pins
import leg_branches
import passive_join
from technology import drawing_grid

SCHEMA = 'flux.assembly.v1'
RESULT_SCHEMA = 'flux.assembly.result.v1'
NPORT_SCHEMA = 'flux.assembly.nport.v1'
NAME = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,79}$')
# x' = a x + b y, y' = c x + d y (Cadence orientation names: MX mirrors y, MY mirrors x; MXR90 = MX then R90).
ORIENTATIONS = {'R0': (1, 0, 0, 1), 'R90': (0, -1, 1, 0), 'R180': (-1, 0, 0, -1), 'R270': (0, 1, -1, 0),
                'MX': (1, 0, 0, -1), 'MY': (-1, 0, 0, 1), 'MXR90': (0, 1, 1, 0), 'MYR90': (0, -1, -1, 0)}
DIRECTIONS = {'bottom': (0, -1), 'top': (0, 1), 'left': (-1, 0), 'right': (1, 0)}
OPTIONS = {'pgs_ground': ('ring', 'port'), 'pgs_pins': ('per_instance', 'merged'), 'reference': ('fixed', 'local'),
           'ring_pins': ('separate', 'merged')}
RING_ROLES = {'gnd': ('GND_RING', 'gnd_ring'), 'vdd_ac_ground': ('VDD_RING', 'vdd_ring')}
# one PGS pin PGS_GND, tied to the ring / VSS in the TOP.
DEFAULT_OPTIONS = {'pgs_ground': 'ring', 'pgs_pins': 'merged', 'reference': 'fixed', 'check_spacing': True,
                   'ring_pins': 'separate', 'shared_ground_nets': [], 'contract': False, 'point_tolerance_um': 0.005,
                   'report_conflicts': False}
# Accepted without a default (so assembly_inputs_hash of existing assemblies does not change): ground nets that may be
# one conductor in the EM cell check.
OPTIONAL_OPTIONS = ('shared_ground_conductors',)
# Placement conflicts with the TOP context (rings, Active keep-outs) that a pre-assembly reports instead of failing.
CONFLICT_CODES = ('assembly_ring_enclosure', 'assembly_ring_leg_cross', 'assembly_keepout')
# Contract mode (hierarchy contract): declared ports only, ring return, contract constraints.
CONTRACT_OPTIONS = {'reference': 'local', 'pgs_ground': 'ring', 'pgs_pins': 'merged'}
CONSTRAINT_KEYS = ('leg_layers', 'leg_shadow_layers', 'min_leg_width', 'keepouts', 'passive_areas')
# signal legs on the PDK's leg layer, the layers below the legs belong
# to Active.  No PDK default is built in: the values come from the interface's layer_rules block (uses.leg_layers /
# leg_keepout_below; interface_v1.constraints, layer_roles.contract_constraints) or, without one, from the
# technology's contract_roles (layer_roles.technology_constraints); with neither the assembly gets no leg-layer
# constraint and an assembly_no_leg_layer_rules warning.
# A technology file may also declare them itself (``contract_constraints``), used when neither of those names any.
GROUND_DEFAULTS = ('GND_PGS', 'GND_RING')


def _error(code, message, instance=None, part='assembly', **extra):
    out = dict(part=part, code=code, message=message, fields=['assembly'])
    if instance is not None:
        out['instance'] = instance
    out.update(extra)
    return out


G = 1e9


def harmonic_limit_hz(f_max_hz, harmonics=7, *, exact=False):
    """Upper automatic grid boundary for the measured maximum carrier."""
    if isinstance(harmonics, bool) or not isinstance(harmonics, int) or harmonics < 1:
        raise ValueError('harmonics must be a positive integer.')
    if isinstance(f_max_hz, bool) or not math.isfinite(f_max_hz) or f_max_hz <= 0:
        raise ValueError('f_max_hz must be a positive finite carrier frequency.')
    needed = harmonics * f_max_hz
    if exact:
        return math.ceil(needed * 1000) / 1000   # Hz precision of the solver grid
    return 10 * G * math.ceil(needed / (10 * G))


def emx_frequencies(extra_hz=(), base_hz=None, f_max_hz=None, harmonics=7, *, exact_limit=False):
    """Wide grid through the requested harmonic, rounded up to a 10 GHz boundary.

    Legacy callers with no f_max_hz get 100 GHz. The step is 0.5 GHz through
    30 GHz, 1 GHz through 60 GHz and 5 GHz above 60 GHz. Exact-limit
    runs add the required harmonic directly instead of rounding to a decade.
    """
    ceiling = None if f_max_hz is None else harmonic_limit_hz(f_max_hz, harmonics, exact=exact_limit)
    if base_hz is not None:
        grid = {float(f) for f in base_hz}
    else:
        end_ghz = 100 if ceiling is None else ceiling / G
        grid = {k * 0.5 * G for k in range(int(2 * min(30, end_ghz)) + 1)}
        grid.update(k * G for k in range(31, min(60, int(end_ghz)) + 1))
        grid.update(k * G for k in range(65, int(end_ghz) + 1, 5))
        if exact_limit and ceiling is not None:
            grid.add(ceiling)
    grid.update(float(f) for f in extra_hz)
    grid = sorted({round(f, 3) for f in grid})
    if ceiling is not None:
        if grid and (base_hz is None or exact_limit) and grid[-1] > ceiling:
            raise ValueError('Extra EMX frequency exceeds the automatic %.3f GHz limit.' % (ceiling / G))
        if not grid or grid[-1] < harmonics * f_max_hz:
            top, needed = (grid[-1] if grid else 0.0) / G, harmonics * f_max_hz / G
            raise ValueError(
                'EMX grid does not cover harmonic %d of %.3f GHz: the solve needs points up to %.3f GHz, the given list ends at '
                '%.3f GHz (harmonic %.1f). Leave frequencies_hz out (Flux then makes the list), add points up to %.3f GHz, or '
                'ask for fewer harmonics (em_spec.harmonics: those of the EMX band, default 7, not those of a circuit '
                'simulation).' % (harmonics, f_max_hz / G, needed, top, top * G / f_max_hz, needed))
    return grid


EMX_FREQUENCIES_HZ = tuple(emx_frequencies())
# Interface hash rule: revision / hash dropped at a section's top level, every float on this grid, canonical JSON.
HASH_GRID = vcoif.GRID


def _grid(value):
    """The hash rule's float snapping, applied recursively (vcoif.snap_tree)."""
    return vcoif.snap_tree(value)


def canonical(value):
    """Canonical form for hashing: ``revision`` / ``hash`` dropped at the top level, floats on the grid."""
    return vcoif.canonical_tree(value)


def canonical_json(value):
    return vcoif.canonical(value)


def digest(value):
    """sha256 of the canonical JSON (the interface section hash, vcoif.section_hash)."""
    return vcoif.section_hash(value)


def raw_digest(value):
    """The OA writer's hash (tfgenGeometryHash): sha256 of json.dumps(sort_keys=True)."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode('utf-8')).hexdigest()


class Transform:
    def __init__(self, origin, orientation):
        self.origin = [float(origin[0]), float(origin[1])]
        self.orientation = orientation
        self.a, self.b, self.c, self.d = ORIENTATIONS[orientation]
        self.swaps = self.a == 0

    def point(self, p):
        x, y = float(p[0]), float(p[1])
        return [round(self.a * x + self.b * y + self.origin[0], 9), round(self.c * x + self.d * y + self.origin[1], 9)]

    def inverse_point(self, p):
        # Orthogonal matrix: inverse = transpose.
        x, y = float(p[0]) - self.origin[0], float(p[1]) - self.origin[1]
        return [round(self.a * x + self.c * y, 9), round(self.b * x + self.d * y, 9)]

    def box(self, box):
        p, q = self.point(box[0]), self.point(box[1])
        return [[min(p[0], q[0]), min(p[1], q[1])], [max(p[0], q[0]), max(p[1], q[1])]]

    def direction(self, name):
        if name not in DIRECTIONS:
            return name
        x, y = DIRECTIONS[name]
        vector = (self.a * x + self.b * y, self.c * x + self.d * y)
        return next(key for key, value in DIRECTIONS.items() if value == vector)

    def pair(self, value):
        return [value[1], value[0]] if self.swaps else list(value)


def _on_grid(value, grid):
    return abs(value / grid - round(value / grid)) < 1e-6


def _shared_problem(value):
    import magconn
    try:
        magconn.normalize_shared(value)
    except ValueError as exc:
        return str(exc)
    return None


def _normalize_options(options, errors):
    out = dict(DEFAULT_OPTIONS)
    if (options or {}).get('contract') is True:
        out.update(CONTRACT_OPTIONS)
    for key, value in (options or {}).items():
        if key not in DEFAULT_OPTIONS and key not in OPTIONAL_OPTIONS:
            errors.append(_error('assembly_option', 'Unknown assembly option %s.' % key))
        elif key in OPTIONS and value not in OPTIONS[key]:
            errors.append(_error('assembly_option', 'Option %s must be one of %s.' % (key, ', '.join(OPTIONS[key]))))
        elif key == 'check_spacing' and not isinstance(value, bool):
            errors.append(_error('assembly_option', 'Option check_spacing must be true or false.'))
        elif key in ('contract', 'report_conflicts') and not isinstance(value, bool):
            errors.append(_error('assembly_option', 'Option contract must be true or false.'))
        elif key == 'point_tolerance_um' and (isinstance(value, bool) or not isinstance(value, (int, float)) or not value >= 0):
            errors.append(_error('assembly_option', 'Option point_tolerance_um must be a non-negative number.'))
        elif key == 'shared_ground_conductors' and _shared_problem(value):
            errors.append(_error('assembly_option', 'Option shared_ground_conductors: %s.' % _shared_problem(value)))
        elif key == 'shared_ground_nets' and (not isinstance(value, list) or not all(isinstance(v, str) for v in value)):
            errors.append(_error('assembly_option', 'Option shared_ground_nets must be a list of net names.'))
        else:
            out[key] = value
    return out


def _instance_layout(instance, transform, errors, contract=False, direct_legs=()):
    """The instance's leg-pin layout in its design frame (``at_top`` -> ``at``).

    A connection point may declare its ``layer`` (checked against the drawn pin, not passed on) and its
    ``contact``; in contract mode a connection point without one lands from below (``bottom``)."""
    layout = copy.deepcopy((instance.get('design') or {}).get('leg_pins') or {})
    extra = instance.get('leg_pins')
    if extra is None:
        return layout or None
    if not isinstance(extra, dict):
        errors.append(_error('assembly_leg_pins', 'leg_pins of %s must be an object keyed by leg.' % instance.get('name'),
                             instance.get('name')))
        return layout or None
    for leg, pins in extra.items():
        if leg in direct_legs:
            continue
        rows = []
        for pin in pins if isinstance(pins, list) else []:
            pin = dict(pin)
            if pin.get('at_top') is not None:
                value = pin.pop('at_top')
                if (not isinstance(value, (list, tuple)) or len(value) != 2 or
                        any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)):
                    errors.append(_error('assembly_leg_pins', 'Pin %s needs at_top = [x, y].' % pin.get('name'), instance.get('name')))
                    continue
                if any(pin.get(key) is not None for key in leg_pins.POSITION_KEYS):
                    errors.append(_error('assembly_leg_pins', 'Pin %s gives at_top and another position.' % pin.get('name'),
                                         instance.get('name')))
                    continue
                pin['at'] = transform.inverse_point(value)
                if contract and pin.get('contact') is None:
                    pin['contact'] = 'bottom'
            pin.pop('layer', None)
            rows.append(pin)
        layout[leg] = rows if isinstance(pins, list) else pins
    return layout


def _legs_frame(design, technology, transform, flux_api, metrics, drawn=None):
    """Leg records of the drawn instance (root / free end in the TOP frame)."""
    plain = copy.deepcopy(design)
    plain.pop('leg_pins', None)
    out = flux_api.generate(plain, technology)
    if not out.get('ok'):
        return []
    lengths = ((metrics or {}).get('leg_pins') or {}).get('legs') or {}
    rows = []
    for leg in leg_pins.legs(out['geometry'], out['grid']):
        rows.append(dict(leg=leg['id'], layer=leg['layer'], net=leg['net'], kind=leg['kind'], part=leg['part'], width=leg['width'],
                         length_um=round(lengths.get(leg['id'], leg['length']), 9),
                         root=transform.point(leg['centerline'][0]), free_end=transform.point(leg['centerline'][-1]),
                         centerline=[transform.point(p) for p in leg['centerline']]))
    for row in rows:
        new = (drawn or {}).get(row['leg'])
        if new:
            row.update(width=new['width'], length_um=round(new['length'], 6), root=transform.point(new['centerline'][0]),
                       free_end=transform.point(new['centerline'][-1]),
                       centerline=[transform.point(p) for p in new['centerline']], redrawn=True)
            if new.get('transition'):
                t = dict(new['transition'])
                t['stub_end'] = transform.point(t['stub_end'])
                t['path_start'] = transform.point(t['path_start'])
                row['transition'] = t
    return rows


def _ring(ring, grid, errors, role='gnd'):
    """Assembly context ring: four rectangles per metal and one ground pin per metal.

    ``role`` ``gnd`` (the GND ring) or ``vdd_ac_ground`` (the VDD ring, an AC ground in EM).
    """
    if ring is None:
        return None
    if not isinstance(ring, dict):
        errors.append(_error('assembly_ring', 'ring must be an object.', part='ring'))
        return None
    role = ring.get('role', role)
    if role not in RING_ROLES:
        errors.append(_error('assembly_ring', 'ring role must be one of %s.' % ', '.join(RING_ROLES), part='ring'))
        return None
    layers = ring.get('layers') or ([ring['layer']] if ring.get('layer') else [])
    width = ring.get('width')
    box = ring.get('outer') or ring.get('inner')
    try:
        width = float(width)
        box = [[float(box[0][0]), float(box[0][1])], [float(box[1][0]), float(box[1][1])]]
    except (TypeError, ValueError, IndexError, KeyError):
        errors.append(_error('assembly_ring', 'ring needs outer (or inner) [[x0, y0], [x1, y1]] and a width in um.', part='ring'))
        return None
    if not layers or not all(isinstance(layer, str) and layer for layer in layers) or len(set(layers)) != len(layers):
        errors.append(_error('assembly_ring', 'ring needs a layer (or distinct layers).', part='ring'))
        return None
    if ring.get('outer') is None:
        box = [[box[0][0] - width, box[0][1] - width], [box[1][0] + width, box[1][1] + width]]
    (x0, y0), (x1, y1) = box
    if not width > 0 or x1 - x0 <= 2 * width or y1 - y0 <= 2 * width:
        errors.append(_error('assembly_ring', 'ring outline must be larger than twice its width.', part='ring'))
        return None
    if not all(_on_grid(v, grid) for v in (x0, y0, x1, y1, width)):
        errors.append(_error('assembly_ring', 'ring outline and width must lie on the %g um drawing grid.' % grid, part='ring'))
        return None
    name = ring.get('pin', RING_ROLES[role][0])
    net = ring.get('net', name)
    encloses = ring.get('encloses', True)
    if not NAME.fullmatch(name) or not NAME.fullmatch(net):
        errors.append(_error('assembly_ring', 'ring pin and net must be pin-style names.', part='ring'))
        return None
    w = width
    gaps = []
    for gap in ring.get('gaps') or []:
        # Openings cut by the layout generator (e.g. where a leg crosses the supply ring): a rectangle, optionally per layer.
        box = gap.get('bbox') if isinstance(gap, dict) else gap
        try:
            box = [[float(box[0][0]), float(box[0][1])], [float(box[1][0]), float(box[1][1])]]
        except (TypeError, ValueError, IndexError, KeyError):
            errors.append(_error('assembly_ring', 'ring gaps are rectangles [[x0, y0], [x1, y1]] (or {bbox, layer}).', part='ring'))
            return None
        if not all(_on_grid(v, grid) for p in box for v in p) or box[1][0] <= box[0][0] or box[1][1] <= box[0][1]:
            errors.append(_error('assembly_ring', 'ring gap %s must be a non-empty rectangle on the drawing grid.' % box, part='ring'))
            return None
        gaps.append(dict(bbox=sorted_box(box), layer=gap.get('layer') if isinstance(gap, dict) else None))
    sides = [[x0, y1 - w, x1, y1], [x0, y0, x1, y0 + w], [x0, y0 + w, x0 + w, y1 - w], [x1 - w, y0 + w, x1, y1 - w]]
    segments = ring.get('segments')
    if segments:
        # The ring as the layout generator drew it (frame with openings): its segment rectangles replace the frame.
        try:
            sides = [[float(b[0][0]), float(b[0][1]), float(b[1][0]), float(b[1][1])] for b in (sorted_box(seg) for seg in segments)]
        except (TypeError, ValueError, IndexError):
            errors.append(_error('assembly_ring', 'ring segments are rectangles [[x0, y0], [x1, y1]].', part='ring'))
            return None
        if not all(_on_grid(v, grid) for r in sides for v in r):
            errors.append(_error('assembly_ring', 'ring segments must lie on the %g um drawing grid.' % grid, part='ring'))
            return None
    polygons, ports = [], []
    centre = round(round((x0 + x1) / 2 / grid) * grid, 9)
    half = round(round(w / 2 / grid) * grid, 9)
    for layer in layers:
        pieces = [list(r) for r in sides]
        for gap in gaps:
            if gap['layer'] in (None, layer):
                pieces = [piece for r in pieces for piece in _subtract(r, gap['bbox'])]
        for a, b, c, d in pieces:
            polygons.append(dict(layer=layer, part='ring', net=net, width=w, group='ASSEMBLY_RING', instance=None,
                                 ring_role=role, points=[[a, b], [c, b], [c, d], [a, d]]))
        # A strip at the outer edge of the top side (EMX snaps a label only to an edge within 4 um): at the centre, or
        # at the middle of the longest top piece when a gap is there.
        top = [p for p in pieces if abs(p[3] - y1) < 1e-9]
        if not top:
            errors.append(_error('assembly_ring', 'The %s ring has no metal left on its top side for its pin.' % role, part='ring'))
            return None
        piece = next((p for p in top if p[0] + half <= centre <= p[2] - half), None) or max(top, key=lambda p: p[2] - p[0])
        cx = centre if piece[0] + half <= centre <= piece[2] - half else round(round((piece[0] + piece[2]) / 2 / grid) * grid, 9)
        pw = min(half, round(round((piece[2] - piece[0]) / 2 / grid) * grid, 9))
        depth = min(w, 1.0)
        ports.append(dict(name=name, layer=layer, bbox=[[round(cx - pw, 9), round(y1 - depth, 9)], [round(cx + pw, 9), y1]],
                          net=net, part='ring', kind='ground', winding='GND', access_direction='top', instance=None,
                          role='ring', ring_role=role))
    record = dict(role=role, outer=[[x0, y0], [x1, y1]], inner=[[x0 + w, y0 + w], [x1 - w, y1 - w]], width=w, layers=list(layers),
                  pin=name, net=net, encloses=bool(encloses))
    if gaps:
        record['gaps'] = gaps
    if segments:
        record['segments'] = [[[r[0], r[1]], [r[2], r[3]]] for r in sides]
    record['hash'] = digest(record)
    return dict(record=record, polygons=polygons, ports=ports)


def sorted_box(box):
    return [[min(box[0][0], box[1][0]), min(box[0][1], box[1][1])], [max(box[0][0], box[1][0]), max(box[0][1], box[1][1])]]


def _subtract(rect, box):
    """Axis-aligned rectangle [x0, y0, x1, y1] minus a box: up to four rectangles."""
    x0, y0, x1, y1 = rect
    (gx0, gy0), (gx1, gy1) = box
    if gx1 <= x0 or gx0 >= x1 or gy1 <= y0 or gy0 >= y1:
        return [rect]
    out = []
    if gy0 > y0:
        out.append([x0, y0, x1, gy0])
    if gy1 < y1:
        out.append([x0, gy1, x1, y1])
    mid0, mid1 = max(y0, gy0), min(y1, gy1)
    if gx0 > x0:
        out.append([x0, mid0, gx0, mid1])
    if gx1 < x1:
        out.append([gx1, mid0, x1, mid1])
    return [r for r in out if r[2] - r[0] > 1e-9 and r[3] - r[1] > 1e-9]


def ring_inputs(assembly):
    """``ring`` (one GND ring) and/or ``rings`` (each with a role) as one list of ring inputs."""
    out = []
    if assembly.get('ring') is not None:
        out.append(dict(assembly['ring'], role=assembly['ring'].get('role', 'gnd')) if isinstance(assembly['ring'], dict)
                   else assembly['ring'])
    rings = assembly.get('rings') or []
    out.extend(rings if isinstance(rings, list) else [rings])
    return out


def build_rings(inputs, grid, errors, merged_pins=False):
    """Ring geometry for every input; ``ring_hash`` covers the GND and VDD rings (contract hash rule)."""
    made = []
    for item in inputs:
        ring = _ring(item, grid, errors)
        if ring is not None:
            made.append(ring)
    roles = [r['record']['role'] for r in made]
    for role in set(roles):
        if roles.count(role) > 1:
            errors.append(_error('assembly_ring', 'Only one %s ring is supported.' % role, part='ring'))
    if merged_pins:
        for ring in made:
            for item in ring['ports'] + ring['polygons']:
                if item.get('net') is not None:
                    item['net'] = 'GND_RING'
            for port in ring['ports']:
                port['name'] = 'GND_RING'
            ring['record'].update(pin='GND_RING', net='GND_RING')
            ring['record']['hash'] = digest(ring['record'])
    return made


def ring_hash(records):
    """sha256 over the GND and VDD ring records (None when neither is present)."""
    by_role = {RING_ROLES[r['role']][1]: {k: v for k, v in r.items() if k != 'hash'} for r in records}
    if not by_role:
        return None
    return digest({key: by_role.get(key) for key in ('gnd_ring', 'vdd_ring')})


def _place(instance_name, out, transform, options, errors, warnings):
    """Transform one generated instance into the TOP frame with prefixed nets."""
    geometry = out['geometry']
    net = lambda value: '%s_%s' % (instance_name, value or 'GND')
    polygons, vias, ports = [], [], []
    for poly in geometry.get('polygons', []):
        item = copy.deepcopy(poly)
        item['points'] = [transform.point(p) for p in poly['points']]
        if poly.get('centerline'):
            item['centerline'] = [transform.point(p) for p in poly['centerline']]
        item['net'] = net(poly.get('net'))
        item['instance'] = instance_name
        polygons.append(item)
    for via in geometry.get('vias', []):
        item = copy.deepcopy(via)
        if transform.swaps:
            square = abs(via['cut_size'][0] - via['cut_size'][1]) < 1e-9
            symmetric = all(abs(via[key][0] - via[key][1]) < 1e-9 for key in ('lower_enclosure', 'upper_enclosure'))
            if not (square and symmetric):
                errors.append(_error('assembly_rotation_via', 'Via %s of %s has a non-square cut or an asymmetric enclosure; '
                                     'orientation %s would turn it (use R0/R180/MX/MY).'
                                     % (via['via_def'], instance_name, transform.orientation), instance_name))
            item['rows'], item['columns'] = via['columns'], via['rows']
            for key in ('cut_spacing', 'cut_size', 'lower_enclosure', 'upper_enclosure'):
                item[key] = transform.pair(via[key])
            if isinstance(via.get('enclosures'), dict):
                item['enclosures'] = {k: transform.pair(v) for k, v in via['enclosures'].items()}
        item['origin'] = transform.point(via['origin'])
        item['bbox'] = transform.box(via['bbox'])
        item['net'] = net(via.get('net'))
        item['instance'] = instance_name
        vias.append(item)
    for port in geometry.get('ports', []):
        item = copy.deepcopy(port)
        item['source_name'] = port['name']
        if port['name'] == 'GND_PGS':
            item['name'] = 'PGS_GND' if options['pgs_pins'] == 'merged' else '%s__PGS_GND' % instance_name
            item['kind'] = 'ground'
            item['role'] = 'pgs'
        elif port['name'] == 'GND_RING':
            item['name'] = '%s__GND_RING' % instance_name
            item['kind'] = 'ground'
            item['role'] = 'design_ring'
        else:
            item['role'] = item.get('kind', 'signal')
        item['bbox'] = transform.box(port['bbox'])
        if item.get('access_direction'):
            item['access_direction'] = transform.direction(port['access_direction'])
        item['net'] = net(port.get('net'))
        item['instance'] = instance_name
        ports.append(item)
    if options['pgs_pins'] == 'merged':
        # One shorted PGS terminal: one net for every PGS pin (OA: a terminal has one net).
        for item in ports:
            if item.get('role') == 'pgs':
                item['net'] = 'PGS_GND'
        for item in polygons + vias:
            if item.get('part') == 'pgs' and item['net'] == net('GND'):
                item['net'] = 'PGS_GND'
    return polygons, vias, ports


COIL_EXCLUDED_PARTS = ('legs', 'tap', 'pgs', 'ground_route', 'ring')
COIL_EXCLUDED_FEATURES = ('leg_stub', 'leg_transition', 'assembly_leg', 'pgs_riser')


def winding_bounds(geometry, transform):
    """Outline of the winding body in the TOP frame: geometry.winding_bounds from body_extent, so the coil_bounds of a
    same-side pair of two or more turns keep the lead crossing below the turns."""
    extent = (geometry.get('metrics') or {}).get('body_extent')
    box = geo.winding_bounds(geometry, extent) if extent else None
    return transform.box(box) if box else None


def coil_bounds(polygons):
    """Outline of the coil winding itself (TOP frame): no legs, stubs, transitions, TAP / CT leads, PGS, PGS_GND
    lead or ring (the layout generator sizes the rings from it; ``bounds`` keeps everything the magnet draws)."""
    return _bounds([p for p in polygons if p.get('part') not in COIL_EXCLUDED_PARTS
                    and p.get('feature') not in COIL_EXCLUDED_FEATURES])


def _bounds(polygons):
    xs = [p[0] for poly in polygons for p in poly['points']]
    ys = [p[1] for poly in polygons for p in poly['points']]
    return [[min(xs), min(ys)], [max(xs), max(ys)]] if xs else None


def _box(points):
    return geo._bbox(points)


def check_widths(polygons, technology):
    """Shapes drawn wider than their metal allows, whatever drew them.  Metal that is too wide only where several
    shapes overlap is left to the mask checks of the structures and to the foundry DRC."""
    most = {layer['name']: geo._rule_number(layer, 'max_width') for layer in technology.get('layers', [])}
    worst = {}
    for poly in polygons:
        limit = most.get(poly['layer']) or 0
        if limit <= 0 or len(poly['points']) < 3:
            continue
        # smallest extent over the four drawing directions; a bent run in one polygon is as wide as its stroke
        extents = [(max(nx * x + ny * y for x, y in poly['points']) - min(nx * x + ny * y for x, y in poly['points'])) / math.hypot(nx, ny)
                   for nx, ny in ((1, 0), (0, 1), (1, 1), (1, -1))]
        bent = len(poly.get('centerline') or ()) > 2 and poly.get('path_piece') is None
        width = min(min(extents), float(poly['width'])) if bent and poly.get('width') else min(extents)
        key = (poly['layer'], poly.get('instance'), poly.get('feature') or poly.get('part'))
        if width > limit + 1e-6 and width > worst.get(key, (0, 0))[0]:
            worst[key] = (width, limit)
    return [_error('assembly_metal_width', 'On %s, %s%s is %.3f um wide; the PDK allows %.3f um.' % (
        layer, '%s ' % owner if owner else '', feature, width, limit), owner, layer=layer, part='assembly')
        for (layer, owner, feature), (width, limit) in sorted(worst.items(), key=str)]


def check_clearance(polygons, vias, technology, limit=200):
    """Shorts and same-layer spacing between different instances and the ring.

    Shapes of one instance were already checked by its generator; here only
    pairs owned by different owners (instance name, or None for the ring).
    """
    rules = {layer['name']: layer for layer in technology.get('layers', [])}
    grid = drawing_grid(technology)
    tolerance = grid * 1.5 + 1e-8
    errors, warnings = [], []
    by_layer = {}
    for poly in polygons:
        by_layer.setdefault(poly['layer'], []).append((poly, _box(poly['points'])))
    for layer, rows in by_layer.items():
        rule = rules.get(layer, {})
        owners = {}
        for row in rows:
            owners.setdefault(row[0].get('instance') or 'ring:%s' % row[0].get('ring_role'), []).append(row)
        keys = list(owners)
        for i, first in enumerate(keys):
            for second in keys[i + 1:]:
                for poly, box in owners[first]:
                    for other, obox in owners[second]:
                        if passive_join.meets(poly, other):
                            continue
                        width = max(float(poly.get('width') or 0), float(other.get('width') or 0))
                        run = max(box[2] - box[0], box[3] - box[1], obox[2] - obox[0], obox[3] - obox[1])
                        clearance = geo._spacing(rule, width, run, False)
                        if geo._bbox_distance(box, obox) > clearance + tolerance:
                            continue
                        distance = geo.polygon_distance(poly['points'], other['points'], limit=clearance + tolerance)
                        who = '%s/%s' % (first or 'ring', second or 'ring')
                        if distance <= 1e-8 and {poly.get('part'), other.get('part')} == {'ring', 'legs'}:
                            ring_poly = poly if poly.get('part') == 'ring' else other
                            leg_poly = other if ring_poly is poly else poly
                            errors.append(_error('assembly_ring_leg_cross', 'A leg of %s crosses the %s ring on %s; a leg and a ring '
                                                 'cannot share a metal where the leg leaves the ring (open the ring there, or move '
                                                 'one of them to another metal).' % (leg_poly.get('instance'), ring_poly.get('ring_role'), layer),
                                                 leg_poly.get('instance'), part='ring', layer=layer))
                        elif distance <= 1e-8:
                            errors.append(_error('assembly_short', 'On %s, %s (%s) and %s (%s) touch or overlap.'
                                                 % (layer, poly['net'], first or 'ring', other['net'], second or 'ring'),
                                                 part='assembly', owners=who, layer=layer))
                        elif distance + tolerance < clearance:
                            errors.append(_error('assembly_spacing', 'On %s, %s and %s are %.3f um apart; the PDK needs %.3f um.'
                                                 % (layer, poly['net'], other['net'], distance, clearance),
                                                 part='assembly', owners=who, layer=layer, distance=round(distance, 6),
                                                 required=round(clearance, 6)))
                        if len(errors) >= limit:
                            return errors, warnings
    for i, a in enumerate(vias):
        for b in vias[i + 1:]:
            if a.get('instance') == b.get('instance') or a['cut_layer'] != b['cut_layer']:
                continue
            clash = geo.via_cut_conflict(a, b)
            if clash:
                errors.append(_error('assembly_' + clash, 'Vias of %s and %s on %s conflict (%s).'
                                     % (a.get('instance'), b.get('instance'), a['cut_layer'], clash)))
    return errors, warnings


def passive_registry_leg(records, magnet, terminal):
    """The Flux pin ID of a joined terminal (standard port or pin ID)."""
    import passive_registry
    model = next(r['model'] for r in records if r['name'] == magnet)
    return passive_registry.resolve_leg(model, terminal)


def _rect_points(box):
    (x0, y0), (x1, y1) = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


AREA_EPS = 1e-6       # um^2: shapes that only touch share no area


def polygon_area(points):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1]))) / 2


def clip_convex(subject, window):
    """Sutherland-Hodgman: ``subject`` (any simple polygon) clipped by a convex ``window``."""
    if sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(window, window[1:] + window[:1])) < 0:
        window = window[::-1]
    out = [list(p) for p in subject]
    for a, b in zip(window, window[1:] + window[:1]):
        if not out:
            break
        def inside(p):
            return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) >= -1e-12
        def cut(p, q):
            dx, dy = q[0] - p[0], q[1] - p[1]
            ex, ey = b[0] - a[0], b[1] - a[1]
            den = ex * dy - ey * dx
            t = (ey * (p[0] - a[0]) - ex * (p[1] - a[1])) / den if den else 0.0
            return [p[0] + dx * t, p[1] + dy * t]
        source, out = out, []
        for i, q in enumerate(source):
            p = source[i - 1]
            if inside(q):
                if not inside(p):
                    out.append(cut(p, q))
                out.append(q)
            elif inside(p):
                out.append(cut(p, q))
    return out


def shared_area(points, window):
    """Area shared by a polygon and a convex window (0 when they only touch)."""
    b, w = _box(points), _box(window)
    if b[2] <= w[0] or b[0] >= w[2] or b[3] <= w[1] or b[1] >= w[3]:
        return 0.0
    clipped = clip_convex(points, window)
    return polygon_area(clipped) if len(clipped) >= 3 else 0.0


def _overlaps(points, box, grid=None):
    """True when a polygon and a rectangle (or convex window) share area; touching edges do not count."""
    window = _rect_points(box) if len(box) == 2 else box
    return shared_area(points, window) > AREA_EPS


def _trim(line, distance):
    """The centreline without its first ``distance`` um (from the root)."""
    line = [list(p) for p in line]
    while len(line) >= 2 and distance > 1e-12:
        (ax, ay), (bx, by) = line[0], line[1]
        span = math.hypot(bx - ax, by - ay)
        if span <= distance + 1e-12:
            distance -= span
            line.pop(0)
            continue
        t = distance / span
        line[0] = [ax + (bx - ax) * t, ay + (by - ay) * t]
        distance = 0
    return line if len(line) >= 2 else []


def _via_metal(via, side):
    """The via array's own metal on its lower / upper layer (cuts + that side's enclosure)."""
    span = [via['columns'] * via['cut_size'][0] + (via['columns'] - 1) * via['cut_spacing'][0],
            via['rows'] * via['cut_size'][1] + (via['rows'] - 1) * via['cut_spacing'][1]]
    enclosure = via[side + '_enclosure']
    return [[via['origin'][k] - span[k] / 2 - enclosure[k] for k in (0, 1)],
            [via['origin'][k] + span[k] / 2 + enclosure[k] for k in (0, 1)]]


def leg_regions(records, parts=('legs',)):
    """Metal footprint of every leg beyond its winding, one convex strip per centreline segment, TOP frame.

    The strip is the leg metal itself (centreline +- half width, no end extension), so a shape just past the
    free end is outside it."""
    out = []
    for record in records:
        for leg in record['legs']:
            if leg.get('part', 'legs') not in parts:
                continue
            half = leg['width'] / 2
            # The root is on the winding centreline: the first half width of the leg is the winding itself.
            line = _trim(leg['centerline'], leg['width'])
            for a, b in zip(line, line[1:]):
                span = math.hypot(b[0] - a[0], b[1] - a[1])
                if span <= 1e-9:
                    continue
                nx, ny = -(b[1] - a[1]) / span * half, (b[0] - a[0]) / span * half
                strip = [[a[0] + nx, a[1] + ny], [b[0] + nx, b[1] + ny], [b[0] - nx, b[1] - ny], [a[0] - nx, a[1] - ny]]
                out.append(dict(instance=record['name'], leg=leg['leg'], layer=leg['layer'], strip=strip, bbox=_box(strip)))
    return out


def _normalize_constraints(constraints, errors):
    out = {key: None for key in CONSTRAINT_KEYS}
    if constraints is None:
        return out
    if constraints == 'contract':
        constraints = {}        # leg layers resolve against the technology in assemble (_contract_leg_layers)
    if not isinstance(constraints, dict):
        errors.append(_error('assembly_constraints', 'constraints must be an object or "contract".'))
        return out
    for key, value in constraints.items():
        if key not in CONSTRAINT_KEYS and key != 'contact_regions':
            errors.append(_error('assembly_constraints', 'Unknown constraint %s.' % key))
            continue
        out[key] = copy.deepcopy(value)
    for key in ('keepouts', 'passive_areas', 'contact_regions'):
        for item in out.get(key) or []:
            try:
                box = item['bbox']
                item['bbox'] = [[float(box[0][0]), float(box[0][1])], [float(box[1][0]), float(box[1][1])]]
                assert isinstance(item['layer'], str)
            except (TypeError, KeyError, IndexError, ValueError, AssertionError):
                errors.append(_error('assembly_constraints', '%s entries need layer and bbox [[x0, y0], [x1, y1]].' % key))
    rows = out['min_leg_width']
    if isinstance(rows, dict):
        rows = [dict(magnet=m, leg=leg, min_width_um=v) for m, legs in rows.items() for leg, v in legs.items()]
    out['min_leg_width'] = rows
    return out


def contract_constraints(technology=None):
    """The leg constraints ``technology`` (dict or snapshot) declares itself as ``contract_constraints``
    {leg_layers, leg_shadow_layers}; None when it declares none."""
    tech = technology.get('_tech', technology) if isinstance(technology, dict) else None
    declared = tech.get('contract_constraints') if isinstance(tech, dict) else None
    if isinstance(declared, dict) and declared.get('leg_layers'):
        return {key: list(declared.get(key) or []) for key in ('leg_layers', 'leg_shadow_layers')}
    return None


def _contract_leg_layers(constraints, tech, contract, warnings):
    """Contract mode without leg layer rules in the constraints: take the technology's contract_roles, else its
    contract_constraints, else leave the
    leg layers unconstrained and warn (there is no default)."""
    if not contract or constraints.get('leg_layers') or constraints.get('leg_shadow_layers'):
        return
    import layer_roles
    found = layer_roles.technology_constraints(tech) or contract_constraints(tech)
    if found:
        constraints.update(found)
    else:
        warnings.append(_error('assembly_no_leg_layer_rules', 'Neither the interface (layer_rules) nor the technology '
                               '(contract_roles / contract_constraints) names the leg layer and the layers under the legs; the leg-layer and '
                               'leg-shadow rules are not applied.'))


def is_contact_structure(keep):
    """An Active contact structure -- a keep-out of kind ``contact_strip``, or ``contact`` with
    ``points`` / ``connection_point`` (the landing pads and strips the layout generator marks) -- is checked by the contact-strip
    rules and is no EM dependency.  A ``contact`` without them is an ordinary keep-out."""
    if not isinstance(keep, dict):
        return False
    if keep.get('kind') == 'contact_strip':
        return True
    return keep.get('kind') == 'contact' and bool(keep.get('points') or keep.get('connection_point'))


def _strip_owner(keep, landings):
    """(instance, leg, [landing]) a contact strip belongs to, or (None, None, problem).

    Declared: ``connection_point`` (and ``points``, which must be the same single name) and ``net`` (the connection
    point's name is ``<net>__...``).  Inferred: the declared connection-point boxes (landings) on the strip's layer
    that share area with the strip.  With fields both must agree; without fields the inference alone decides."""
    layer = keep.get('layer')
    rect = _rect_points(keep['bbox'])
    inferred = [l for l in landings if l.get('layer') == layer and l.get('instance') and shared_area(_rect_points(l['bbox']), rect) > AREA_EPS]
    inferred_owners = {(l['instance'], l['leg']) for l in inferred}
    named = keep.get('connection_point')
    points = keep.get('points')
    if points is not None and (not isinstance(points, list) or (named is not None and points != [named])):
        return None, None, 'points %r do not match connection_point %r' % (points, named)
    names = [named] if named else list(points or [])
    if names:
        chosen = [l for l in inferred if l.get('name') in names]
        if {landing['name'] for landing in chosen} != set(names):
            return None, None, 'connection point(s) %s not declared on %s' % (sorted(set(names) - {l.get('name') for l in chosen}), layer)
        net = keep.get('net')
        if net is not None and any(not str(l['name']).startswith(str(net) + '__') for l in chosen):
            return None, None, 'net %r does not match connection point(s) %s' % (net, names)
        owners = {(l['instance'], l['leg']) for l in chosen}
        if len(owners) != 1:
            return None, None, 'connection points %s are on several legs' % names
        if inferred_owners != owners:
            return None, None, ('declared owner %s.%s, but the strip meets the connection-point boxes of %s'
                                % (list(owners)[0] + (sorted('%s.%s' % o for o in inferred_owners) or 'none',)))
        return list(owners)[0][0], list(owners)[0][1], chosen
    if len(inferred_owners) != 1:
        return None, None, ('no net / connection_point given and the strip meets the connection-point boxes of %s'
                            % (sorted('%s.%s' % o for o in inferred_owners) or 'no leg'))
    owner = list(inferred_owners)[0]
    return owner[0], owner[1], [l for l in inferred if (l['instance'], l['leg']) == owner]


def _strip_gap(rect, boxes, layer, instance, leg, polygons, vias, records):
    """contact_clearance of a structure against the assembly's metal on ``layer`` (rings included) with the exemption
    windows on its own leg."""
    metal = [p['points'] for p in polygons if p['layer'] == layer]
    for via in vias:
        for side in ('lower', 'upper'):
            if via[side] == layer:
                metal.append(_rect_points(_via_metal(via, side)))
    record = next((r for r in records or [] if r['name'] == instance), None)
    row = next((l for l in (record or {}).get('legs') or [] if l['leg'] == leg), None)
    windows = []
    for box in boxes:
        windows += leg_window(row['centerline'], row['width'], box) if row and row.get('centerline') else [box]
    return contact_clearance(rect, boxes, metal, windows)


def _check_contact_strips(strips, polygons, vias, landings, rules, records=None, candidates=()):
    """An Active contact strip (from a capacitor / gm up to a leg landing) belongs to Active.  With
    the metal of its own leg it may overlap or touch, but the overlap must cover and stay inside that leg's connection-point
    box(es) (the pin is that overlap); to every other Passive metal (the other leg, the coil, other magnets, rings,
    PGS leads, via metal) the layer spacing applies, same net included (cells do not merge)."""
    errors = []
    for keep in strips:
        name = keep.get('name', keep.get('bbox'))
        try:
            rect = _rect_points(keep['bbox'])
        except (KeyError, TypeError, ValueError):
            errors.append(_error('assembly_contact_strip', 'Contact strip %s has no valid bbox.' % (name,)))
            continue
        layer = keep.get('layer')
        instance, leg, chosen = _strip_owner(keep, landings)
        if instance is None:
            errors.append(_error('assembly_contact_strip', 'Contact strip %s: %s.' % (name, chosen), layer=layer))
            continue
        boxes = [_rect_points(l['bbox']) for l in chosen]
        own = [p for p in polygons if p.get('instance') == instance and p['layer'] == layer and (
            p.get('leg') == leg or (p.get('part') == 'legs' and not p.get('leg') and
                                    any(shared_area(p['points'], box) > AREA_EPS for box in boxes)))]
        own_ids = {id(p) for p in own}
        # A terminal can have several landing figures. A strip must cover at least
        # one figure of each declared terminal, and may reach another figure of it.
        covered = {landing['name'] for landing, box in zip(chosen, boxes)
                   if shared_area(box, rect) >= polygon_area(box) - AREA_EPS}
        missing = {landing['name'] for landing in chosen} - covered
        if missing:
            errors.append(_error('assembly_contact_strip', 'Contact strip %s does not cover a connection-point box for %s.'
                                 % (name, ', '.join(sorted(missing))), instance, layer=layer))
        outside = [geo._bbox(rect)]
        for landing in chosen:
            outside = [piece for part in outside for piece in _subtract(part, landing['bbox'])]
        for poly in own:
            overlap = sum(shared_area(poly['points'], _rect_points([part[:2], part[2:]])) for part in outside)
            if overlap > AREA_EPS:
                errors.append(_error('assembly_contact_strip', 'Contact strip %s overlaps leg %s.%s outside its connection-point '
                                     'box (%.3f um^2).' % (name, instance, leg, overlap), instance, layer=layer))
                break
        gap = _strip_gap(rect, boxes, layer, instance, leg, polygons, vias, records)
        if not keep.get('provisional') and not clearance_excludes(gap):
            errors.append(_error('assembly_contact_strip_gap', 'Contact strip %s is marked as an Active contact structure but '
                                 'is %.3f um from Passive metal on %s (outside its leg\'s exemption window); up to %.3f um it '
                                 'is an EM input, not a contact strip.' % (name, gap, layer, CONTACT_STRIP_MIN_PASSIVE_GAP_UM),
                                 instance, layer=layer, gap=gap))
        kb = geo._bbox(rect)
        rule = rules.get(layer, {})
        spacing = geo._spacing(rule, min(kb[2] - kb[0], kb[3] - kb[1]), max(kb[2] - kb[0], kb[3] - kb[1]), False)
        others = [(p.get('instance'), p.get('leg') or p.get('part'), p['points']) for p in polygons
                  if p['layer'] == layer and id(p) not in own_ids]
        for via in vias:
            for side in ('lower', 'upper'):
                if via[side] == layer:
                    others.append((via.get('instance'), 'via', _rect_points(_via_metal(via, side))))
        for owner, what, points in others:
            if geo._bbox_distance(geo._bbox(points), kb) >= spacing - 1e-9:
                continue
            gap = geo.polygon_distance(points, rect)
            if gap + 1e-9 < spacing:
                errors.append(_error('assembly_keepout_spacing', 'Contact strip %s is %.3f um from %s %s on %s; the PDK needs '
                                     '%.3f um (only its own leg %s.%s may touch it).'
                                     % (name, gap, owner or 'ring', what, layer, spacing, instance, leg), owner, layer=layer, gap=gap))
                break
    return errors


def _check_unmarked_contacts(keepouts, polygons, vias, landings, records):
    """A keep-out that shares area with a connection-point box and is clear of the Passive metal by the contact-strip
    distance is a contact structure by distance (no EM input) but not marked so: the marking and the distance must
    agree (assembly_contact_strip_gap)."""
    errors = []
    for keep in keepouts:
        if keep.get('provisional'):
            continue
        try:
            rect = _rect_points(keep['bbox'])
        except (KeyError, TypeError, ValueError):
            continue
        layer = keep.get('layer')
        hits = [l for l in landings if l.get('layer') == layer and l.get('instance') and
                shared_area(_rect_points(l['bbox']), rect) > AREA_EPS]
        owners = {(l['instance'], l['leg']) for l in hits}
        if len(owners) != 1:
            continue
        instance, leg = list(owners)[0]
        gap = _strip_gap(rect, [_rect_points(l['bbox']) for l in hits], layer, instance, leg, polygons, vias, records)
        if clearance_excludes(gap) and gap is not None and gap != float('inf'):
            errors.append(_error('assembly_contact_strip_gap', 'Keep-out %s meets connection point(s) %s and is %.3f um clear of '
                                 'the Passive metal: it is a contact structure by distance but not marked contact_strip.'
                                 % (keep.get('name', keep['bbox']), sorted(l['name'] for l in hits), gap), instance, layer=layer))
    return errors


def _clip_box(rect, box):
    """Intersection of two axis-parallel rectangles (as 4-point lists); empty -> a degenerate rectangle."""
    a, b = geo._bbox(rect), geo._bbox(box)
    x0, y0, x1, y1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        x1, y1 = x0, y0
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _layer_span(layers):
    """A range such as 'M1-M6' for a run of numbered metals, else the names joined."""
    names = sorted(layers, key=lambda n: (int(n[1:]) if re.fullmatch(r'M\d+', n) else 999, n))
    nums = [int(n[1:]) for n in names if re.fullmatch(r'M\d+', n)]
    if len(nums) == len(names) > 1 and nums == list(range(nums[0], nums[0] + len(nums))):
        return '%s-%s' % (names[0], names[-1])
    return ', '.join(names)


def check_constraints(records, polygons, vias, constraints, grid):  # noqa: C901
    """Leg rules: leg metal, nothing of Passive on the leg shadow layers (the declared shadow layers; the PDK's
    leg_keepout_below from interface layer_rules) under the legs, Active keep-outs, leg width."""
    errors, warnings = [], []
    layers = constraints.get('leg_layers')
    if layers:
        for record in records:
            for leg in record['legs']:
                if leg['layer'] in layers:
                    continue
                if leg.get('part') == 'legs':
                    warnings.append(_error('assembly_leg_layer', 'Leg %s.%s is on %s; legs may use only %s.'
                                         % (record['name'], leg['leg'], leg['layer'], ', '.join(layers)), record['name']))
                else:
                    warnings.append(_error('assembly_tap_lead_layer', 'TAP lead %s.%s is on %s (legs: %s); it is not a '
                                           'contract leg.' % (record['name'], leg['leg'], leg['layer'], ', '.join(layers)), record['name']))
    regions = leg_regions(records)
    def metal(polys, cuts):
        found = [(poly['layer'], poly['points'], poly.get('instance'), poly.get('part')) for poly in polys if poly.get('instance')]
        for via in cuts:
            for side in ('lower', 'upper'):
                found.append((via[side], _rect_points(_via_metal(via, side)), via.get('instance'), via.get('part')))
        return found
    shapes = metal(polygons, vias)
    # Active itself declares the leg branches: below the legs they are no surprise to it (its keep-outs still hold).
    undeclared = metal([q for q in polygons if q.get('branch') is None], [v for v in vias if v.get('branch') is None])
    shadow = set(constraints.get('leg_shadow_layers') or [])
    automatic = {r['name']: r for r in records if r.get('shield_extents')}

    def hint(instance, part, region):
        """An automatic PGS reaches past the coil edge, where the legs start: the size that ends there."""
        record = automatic.get(instance)
        if part != 'pgs' or record is None or region['instance'] != instance:
            return ''
        x, y = record['origin']
        edge = min(max(abs(px - x), abs(py - y)) for px, py in region['strip'])
        return '  Its size is automatic (%.6g um, beyond the coil edge): give pgs_extent, %.6g um at most.' % (
            record['shield_extents']['pgs_extent'], math.floor(edge / grid + 1e-6) * grid)
    if shadow:
        seen = set()
        for layer, points, instance, part in undeclared:
            if layer not in shadow:
                continue
            for region in regions:
                if _overlaps(points, region['strip']):
                    key = (instance, part, layer, region['instance'], region['leg'])
                    if key not in seen:
                        seen.add(key)
                        errors.append(_error('assembly_leg_shadow', '%s %s on %s lies under leg %s.%s; %s under the legs '
                                             'belong to Active.%s' % (instance, part, layer, region['instance'], region['leg'],
                                                                      _layer_span(shadow), hint(instance, part, region)),
                                             instance, layer=layer))
    all_keepouts = constraints.get('keepouts') or []
    # An Active top-metal contact strip (kind contact_strip) may reach between the legs; it is checked by its own
    # rules (_check_contact_strips) and skipped by the generic keep-out rules below.
    keepouts = [k for k in all_keepouts if not is_contact_structure(k)]
    allowed = constraints.get('_landings') or []
    errors.extend(_check_contact_strips([k for k in all_keepouts if is_contact_structure(k)], polygons, vias,
                                        allowed, constraints.get('_rules') or {}, records))
    errors.extend(_check_unmarked_contacts([k for k in all_keepouts if not is_contact_structure(k)], polygons, vias, allowed,
                                           records))
    def outside_landings(points, keep, layer):
        # Passive may overlap an Active structure only at a declared connection point.
        total = shared_area(points, _rect_points(keep['bbox']))
        if total <= AREA_EPS:
            return False
        (kx0, ky0), (kx1, ky1) = keep['bbox']
        inside = 0.0
        for item in allowed:
            if item['layer'] != layer:
                continue
            (ax0, ay0), (ax1, ay1) = item['bbox']
            box = [[max(kx0, ax0), max(ky0, ay0)], [min(kx1, ax1), min(ky1, ay1)]]
            if box[1][0] > box[0][0] and box[1][1] > box[0][1]:
                inside += shared_area(points, _rect_points(box))
        return total - inside > AREA_EPS
    rules = constraints.get('_rules') or {}
    for keep in keepouts:
        # Passive and Active do not merge across cells, so a gap narrower than the layer spacing between the
        # Passive metal (as a union: a gap one Passive shape covers is no gap) and an Active structure is an M*.S
        # violation, same net or not; touching / overlapping inside a declared pin box is the connection itself.
        if not rules:
            break
        rect = _rect_points(keep['bbox'])
        kb = geo._bbox(rect)
        rule = rules.get(keep['layer'], {})
        spacing = geo._spacing(rule, min(kb[2] - kb[0], kb[3] - kb[1]), max(kb[2] - kb[0], kb[3] - kb[1]), False)
        near = [points for layer, points, _instance, _part in shapes if layer == keep['layer'] and
                geo._bbox_distance(geo._bbox(points), kb) < spacing - 1e-9]
        if not near:
            continue
        window = [[kb[0] - spacing, kb[1] - spacing], [kb[2] + spacing, kb[3] + spacing]]
        slot = None
        for points in near:
            # abutting (distance 0, no shared area) outside a declared landing is a contact Active did
            # not declare; it is reported as a 0 um gap.
            if shared_area(points, rect) > AREA_EPS:
                continue
            contact = _contact_outside(points, rect, keep['layer'], allowed)
            if contact is not None:
                slot = (0.0, contact)
                break
        slot = slot or junction_notch(near + [rect], window, spacing, grid)
        if slot:
            errors.append(_error('assembly_keepout_spacing', 'Passive metal on %s leaves a %.3f um gap to the Active structure %s '
                                 'at %s; the PDK needs %.3f um (cells do not merge).'
                                 % (keep['layer'], slot[0], keep.get('name', keep['bbox']), slot[1], spacing), layer=keep['layer'],
                                 gap=slot[0]))
    for keep in keepouts:
        hit = next(((instance, part) for layer, points, instance, part in shapes
                    if layer == keep['layer'] and outside_landings(points, keep, layer)), None)
        if hit:
            errors.append(_error('assembly_keepout', '%s %s overlaps the Active keep-out %s on %s.'
                                 % (hit[0], hit[1], keep.get('name', keep['bbox']), keep['layer']), hit[0], layer=keep['layer']))
    areas = constraints.get('passive_areas') or []
    for area in areas:
        for keep in keepouts:
            if keep['layer'] == area['layer'] and _overlaps(_rect_points(area['bbox']), keep['bbox'], grid):
                errors.append(_error('assembly_keepout', 'Declared Passive area %s on %s overlaps the Active keep-out %s.'
                                     % (area['bbox'], area['layer'], keep.get('name', keep['bbox'])), layer=area['layer']))
    if layers:
        # Any other metal of Passive in a leg's footprint (e.g. a leg widening) must be a declared Passive area.
        for layer, points, instance, part in undeclared:
            if layer in layers or layer in shadow:
                continue
            for region in regions:
                if not _overlaps(points, region['strip']):
                    continue
                total = polygon_area(points)
                inside = any(a['layer'] == layer and shared_area(points, _rect_points(a['bbox'])) >= total - AREA_EPS for a in areas)
                if not inside:
                    warnings.append(_error('assembly_undeclared_area', '%s %s on %s lies in the footprint of leg %s.%s without a '
                                         'declared Passive area.' % (instance, part, layer, region['instance'], region['leg']),
                                         instance, layer=layer))
                break
    for item in constraints.get('min_leg_width') or []:
        record = next((r for r in records if r['name'] == item.get('magnet')), None)
        leg = next((l for l in (record or {}).get('legs', []) if l['leg'] == item.get('leg')), None)
        if leg is None:
            errors.append(_error('assembly_min_leg_width', 'Minimum width given for unknown leg %s.%s.'
                                 % (item.get('magnet'), item.get('leg'))))
        elif leg['width'] + 1e-9 < float(item['min_width_um']):
            errors.append(_error('assembly_min_leg_width', 'Leg %s.%s is %.4g um wide; Active needs at least %.4g um.'
                                 % (item['magnet'], item['leg'], leg['width'], float(item['min_width_um'])), item['magnet']))
    return errors, warnings


def _check_absolute_pins(instance, transform, out, errors, tolerance):
    """Connection points are fixed: every at_top pin is drawn centred on its point
    (both coordinates, within ``tolerance``) and on its declared layer."""
    asked = {}
    for pins in (instance.get('leg_pins') or {}).values():
        for pin in pins if isinstance(pins, list) else []:
            if pin.get('at_top') is not None:
                asked[pin['name']] = ([float(pin['at_top'][0]), float(pin['at_top'][1])], pin.get('layer'),
                                      pin.get('bbox_top') is not None)
    for port in out['geometry'].get('ports', []):
        if port['name'] not in asked:
            continue
        (x0, y0), (x1, y1) = transform.box(port['bbox'])
        centre = [(x0 + x1) / 2, (y0 + y1) / 2]
        want, layer, declared = asked[port['name']]
        # A declared rectangle is drawn exactly (each one of a multi-rectangle point); its centre need not be ``at``.
        if not declared and max(abs(centre[0] - want[0]), abs(centre[1] - want[1])) > tolerance + 1e-9:
            errors.append(_error('assembly_pin_moved', 'Pin %s is drawn at %s, not at its connection point %s (tolerance %g um); '
                                 'a connection point must lie on the leg centreline.'
                                 % (port['name'], [round(c, 6) for c in centre], want, tolerance), instance['name']))
        if layer is not None and layer != port['layer']:
            errors.append(_error('assembly_point_layer', 'Connection point %s is declared on %s but its leg is %s.'
                                 % (port['name'], layer, port['layer']), instance['name']))


def direct_legs(instance):
    """Legs whose pins the assembly places itself: redrawn legs and legs with a declared pin rectangle."""
    legs = set(instance.get('legs') or {})
    for leg, pins in (instance.get('leg_pins') or {}).items():
        if isinstance(pins, list) and any(pin.get('bbox_top') is not None for pin in pins):
            legs.add(leg)
    return legs


def _direct_rows(instance, transform, contract):
    """Leg pins placed by the assembly itself: every pin of an overridden leg and every pin with a declared
    rectangle (``bbox_top``), in the instance frame: ``{leg: [row]}``."""
    out = {}
    direct = direct_legs(instance)
    for leg, pins in (instance.get('leg_pins') or {}).items():
        if leg not in direct:
            continue
        for pin in pins if isinstance(pins, list) else []:
            row = dict(pin)
            if row.get('at_top') is not None:
                row['at'] = transform.inverse_point(row.pop('at_top'))
                if contract and row.get('contact') is None:
                    row['contact'] = 'bottom'
            if row.get('bbox_top') is not None:
                box = row.pop('bbox_top')
                row['bbox'] = _inverse_box_t(transform, box)
            row.pop('layer', None)
            out.setdefault(leg, []).append(row)
    return out


def _inverse_box_t(transform, box):
    p, q = transform.inverse_point(box[0]), transform.inverse_point(box[1])
    return [[min(p[0], q[0]), min(p[1], q[1])], [max(p[0], q[0]), max(p[1], q[1])]]


def _line_length(line):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(line, line[1:]))


def _same_line(a, b, tol=1e-6):
    return len(a) == len(b) and all(abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol for p, q in zip(a, b))


def apply_leg_overrides(out, overrides, rows, technology, grid, errors, name, branches=()):
    """Redraw overridden legs and place the assembly's own leg pins.

    ``overrides`` ``{leg: {path: [[x, y], ...] (instance frame, root first), width: um}}``: the leg is
    redrawn as an octilinear path of that width on the leg metal (90/45 degree corners), independent of the
    coil width; the generated leg is kept as the root stub (part body, ``leg_stub``) so the coil-to-leg
    transition is the plain overlap of the two (same net).  Only signal legs are overridden; TAP leads keep
    their length.  ``rows`` ``{leg: [pin]}``: pins with a declared rectangle (``bbox``) are drawn exactly
    there (the rectangle must lie on the leg metal); other pins are placed by leg_pins on the (new) leg.
    ``branches``: side runs of the legs (leg_branches), drawn first, so a pin may lie on them.
    Returns ``{leg: leg record}`` of the drawn legs (instance frame) and appends the ports.
    """
    geometry = out['geometry']
    plain = {leg['id']: leg for leg in leg_pins.legs(geometry, grid)}
    drawn = {}
    builder = None
    for leg_id, spec in (overrides or {}).items():
        leg = plain.get(leg_id)
        if leg is None or leg['part'] != 'legs':
            errors.append(_error('assembly_leg_override', '%s: leg %s cannot be redrawn (only signal legs; available: %s).'
                                 % (name, leg_id, ', '.join(k for k, v in plain.items() if v['part'] == 'legs')), name))
            continue
        width = float(spec.get('width') or max(leg['width'], float(spec.get('min_width') or 0)))
        rule = {layer['name']: layer for layer in technology.get('layers', [])}.get(leg['layer'], {})
        minimum = float(rule.get('min_width') or 0.0)
        if width < minimum - 1e-9:
            # never below the PDK minimum width, whatever the rule policy.
            errors.append(_error('assembly_leg_width', '%s: leg %s would be %.3g um wide, below the %s minimum width %.3g um.'
                                 % (name, leg_id, width, leg['layer'], minimum), name))
            continue
        path = [list(map(float, p)) for p in spec['path']]
        if len(path) < 2:
            errors.append(_error('assembly_leg_override', '%s: leg %s needs at least two path points.' % (name, leg_id), name))
            continue
        for a, b in zip(path, path[1:]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            if (abs(dx) > 1e-9 and abs(dy) > 1e-9 and abs(abs(dx) - abs(dy)) > 1e-6) or (abs(dx) < 1e-9 and abs(dy) < 1e-9):
                errors.append(_error('assembly_leg_path', '%s: leg %s path segment %s -> %s is not 0/45/90 degrees.'
                                     % (name, leg_id, a, b), name))
                break
        else:
            # The replaced leg is removed; only its root part up to the new leg (coil side) is kept and redrawn
            # as the stub, so no piece of the former leg is left in the layout.
            # a leg drawn as a terminal route of another part goes too.
            geometry['polygons'] = [poly for poly in geometry['polygons'] if not (
                (poly.get('part') == 'legs' or poly.get('terminal_route') == leg_id) and
                poly.get('layer') == leg['layer'] and poly.get('centerline') and
                (_same_line(poly['centerline'], leg['centerline']) or _same_line(poly['centerline'][::-1], leg['centerline'])))]
            if builder is None:
                builder = geo.GeometryBuilder(out['design']['parameters'], out['design']['layers'], technology,
                                              dict(ok=True, errors=[], warnings=[], geometry=geometry))
            along, _offset, _beyond = leg_pins.project(leg, path[0])
            keep = min(leg['length'], max(along + width / 2, leg['width']))
            bridge = _parallel_bridge(leg, path, width, geometry)
            # The junction rectangle only replaces metal the generated leg had: the leg must start within the
            # generated leg (plus an explicit max_root_bridge_um) and overlap it across, else no silent bridge.
            reach = leg['length'] + float(spec.get('max_root_bridge_um') or 0.0)
            if bridge and (along > reach + 1e-6 or _offset > (leg['width'] + width) / 2 - 1e-6):
                bridge = None
            if bridge:
                # Axis-parallel leg: the stub is kept only inside the coil outline, and the junction
                # from the root to the leg start is one rectangle as wide as the LEG (never wider): no stub overhang
                # beside a narrower leg (e.g. towards an Active bar, top-metal spacing rule), no slot beside a wider
                # one.
                keep = min(leg['length'], max(bridge['keep'], grid * 2))
            stub_line = _truncate(leg['centerline'], keep, grid)
            stubs = []
            if len(stub_line) >= 2:
                before = len(builder.errors)
                stub = builder.add_path(stub_line, leg['width'], leg['layer'], 'body', leg['net'], feature='leg_stub', leg=leg_id)
                if len(builder.errors) > before or not stub.get('points'):
                    errors.extend(dict(e, instance=name, message='%s: leg %s stub: %s' % (name, leg_id, e.get('message')))
                                  for e in builder.errors[before:])
                    continue
                stubs = [q for q in geometry['polygons'] if q.get('feature') == 'leg_stub' and q.get('leg') == leg_id]
            if bridge:
                fill_poly = builder.add_polygon(_rect_points(bridge['fill']), leg['layer'], 'body', leg['net'],
                                                feature='leg_transition', leg=leg_id)
                stubs = stubs + [fill_poly]
            transition = _root_transition(path, width, leg, stubs, grid, float(spec.get('max_root_bridge_um') or 0.0))
            if bridge:
                transition['fill'] = bridge['fill']
            transition['stub_kept_um'] = round(keep, 6)
            if transition.get('error'):
                errors.append(_error('assembly_leg_disconnected', '%s: leg %s: %s' % (name, leg_id, transition['error']), name,
                                     transition=transition))
                continue
            path = transition.pop('path')
            geometry['ports'] = [p for p in geometry['ports'] if not (p['name'] == leg_id and not p.get('custom_leg_pin'))]
            before = len(builder.errors)
            poly = builder.add_path(path, width, leg['layer'], 'legs', leg['net'], feature='assembly_leg', leg=leg_id)
            if len(builder.errors) > before or not poly.get('points'):
                errors.extend(dict(e, instance=name, message='%s: leg %s: %s' % (name, leg_id, e.get('message')))
                              for e in builder.errors[before:])
                continue
            line = poly['centerline']
            over = _over_coil(poly, geometry, leg, width)
            if over > AREA_EPS:
                errors.append(_error('assembly_leg_over_coil', '%s: redrawn leg %s covers %.1f um^2 of the coil winding '
                                     'outside its own root; the leg path does not fit this coil.' % (name, leg_id, over), name,
                                     area_um2=round(over, 3)))
                continue
            fill = None if bridge else _transition_fill(stubs, line, width)
            if fill:
                # a leg wider than / offset from the coil-side stub leaves a step whose slot to the winding is
                # narrower than the metal spacing.  The envelope of stub and leg over the stub's length
                # (from the root on the winding) is filled, so the junction is one continuous metal.
                builder.add_polygon(_rect_points(fill), leg['layer'], 'body', leg['net'], feature='leg_transition', leg=leg_id)
                transition['fill'] = fill
            drawn[leg_id] = dict(leg, centerline=line, length=_line_length(line), width=width, overridden=True,
                                 stub=leg['centerline'], transition=transition)
    legs = dict(plain, **drawn)
    side = leg_branches.draw(geometry, branches, legs, out.get('design'), technology, errors, name)
    if side:
        geometry.setdefault('metrics', {})['leg_branches'] = side
    placed = []
    for leg_id, pins in (rows or {}).items():
        leg = legs.get(leg_id)
        if leg is None:
            terminal = next((p for p in geometry['ports'] if p['name'] == leg_id
                             and p.get('kind') == 'tap' and p.get('access_direction') == 'internal'), None)
            lateral = [p for p in geometry['ports'] if p['name'] == leg_id and p.get('lateral')]
            boxes = [pin.get('bbox') for pin in pins]
            if lateral and all(boxes):
                # A TAP that leaves sideways: a declared rectangle on the metal it already has is taken as it is.
                metal = [q['points'] for q in geometry['polygons'] if q.get('part') == 'tap' and q['layer'] == lateral[0]['layer']
                         and leg_id in (q.get('tap_terminal'), q.get('terminal_route'))]
                off = [pin['name'] for pin, box in zip(pins, boxes) if not geo.rect_coverage([*box[0], *box[1]], metal)[0]]
                if off:
                    errors.append(_error('assembly_pin_off_metal', '%s: pin %s is not fully on the %s metal of the sideways TAP %s.'
                                         % (name, ', '.join(off), lateral[0]['layer'], leg_id), name))
                    continue
                geometry['ports'] = [p for p in geometry['ports'] if not any(p is q for q in lateral)]
                for pin, box in zip(pins, boxes):
                    placed.append(dict(lateral[0], name=pin['name'], bbox=box, leg=leg_id, declared_bbox=True, custom_leg_pin=True,
                                       access_direction='internal', contact='bottom', emx_contact='bottom'))
                continue
            if terminal is not None and len(pins) == 1:
                pin = pins[0]
                # A tap without a lead can be named at its existing landing. It cannot be moved or extended.
                box = pin.get('bbox')
                if box and pin.get('contact') in (None, 'bottom') and (
                        _same_line(box, terminal['bbox']) or (pin.get('centered_contact') and
                        geo.rect_coverage([*box[0], *box[1]], [_rect_points(terminal['bbox'])])[0])):
                    geometry['ports'].remove(terminal)
                    placed.append(dict(terminal, name=pin['name'], bbox=box, leg=leg_id, declared_bbox=True,
                                       contact='bottom', emx_contact='bottom'))
                    continue
            errors.append(_error('leg_pin_unknown_leg', '%s: leg %s does not exist.' % (name, leg_id), name))
            continue
        if leg_id not in drawn:
            geometry['ports'] = [p for p in geometry['ports'] if not (p['name'] == leg_id and not p.get('custom_leg_pin'))]
        for pin in pins:
            found = leg_branches.port(side, leg_id, pin, geometry, grid)
            if found:
                placed.append(found)
                continue
            try:
                clean = leg_pins.normalize_layout({leg_id: [{k: v for k, v in pin.items() if k != 'bbox'}]})[leg_id][0]
            except ValueError as exc:
                errors.append(_error('leg_pin_layout', '%s: %s' % (name, exc), name))
                continue
            if pin.get('bbox') is not None:
                port, problem = _declared_port(leg, clean, pin['bbox'], geometry, grid)
            else:
                port, problem = leg_pins.place(leg, clean, grid)
            if problem:
                errors.append(dict(problem, instance=name, message='%s: %s' % (name, problem['message'])))
                continue
            placed.append(port)
    for problem in leg_pins.overlaps(placed, allow_same_terminal=True):
        errors.append(dict(problem, instance=name, message='%s: %s' % (name, problem['message'])))
    geometry['ports'] = placed + geometry['ports']
    if builder is not None:
        out['geometry']['bounds'] = [[min(p[0] for q in geometry['polygons'] for p in q['points']),
                                      min(p[1] for q in geometry['polygons'] for p in q['points'])],
                                     [max(p[0] for q in geometry['polygons'] for p in q['points']),
                                      max(p[1] for q in geometry['polygons'] for p in q['points'])]]
        layers = {leg['layer'] for leg in drawn.values()}
        check = dict(polygons=[q for q in geometry['polygons'] if q['layer'] in layers], vias=[], ports=[], metrics={})
        notes = []
        found, _components = geo.validate_geometry(check, technology, expected_windings=[], rule_policy='warn', warnings=notes)
        errors.extend(dict(e, instance=name, message='%s: redrawn leg: %s' % (name, e.get('message'))) for e in found)
        # Pairwise same-net spacing does not see a gap another shape fills; the junction is checked on the union.
        out.setdefault('warnings', []).extend(dict(n, message='redrawn leg: ' + n.get('message', ''))
                                              for n in notes if n.get('code') != 'same_net_spacing')
        rules = {layer['name']: layer for layer in technology.get('layers', [])}
        for leg_id, leg in drawn.items():
            spacing = geo._spacing(rules.get(leg['layer'], {}), leg['width'], leg['width'], True)
            fill = (leg.get('transition') or {}).get('fill')
            stub = [q for q in geometry['polygons'] if q.get('leg') == leg_id and q.get('feature') == 'leg_stub']
            if not stub:
                continue
            pts = [p for q in stub for p in q['points']] + ([fill[0], fill[1]] if fill else []) + [leg['centerline'][0]]
            window = [[min(p[0] for p in pts) - spacing, min(p[1] for p in pts) - spacing],
                      [max(p[0] for p in pts) + spacing, max(p[1] for p in pts) + spacing]]
            same = [q['points'] for q in check['polygons'] if q.get('net') == leg['net']]
            slot = junction_notch(same, window, spacing, grid)
            if slot:
                errors.append(_error('assembly_leg_notch', '%s: the junction of leg %s with the coil leaves a %.3f um slot at %s '
                                     '(metal spacing %.3f um).' % (name, leg_id, slot[0], slot[1], spacing), name))
    return drawn


def _segment_in_box(p, q, box):
    """Parameter interval [t0, t1] (0..1) of segment p->q inside the closed box, or None (Liang-Barsky)."""
    (x0, y0), (x1, y1) = box
    t0, t1 = 0.0, 1.0
    dx, dy = q[0] - p[0], q[1] - p[1]
    for pk, qk in ((-dx, p[0] - x0), (dx, x1 - p[0]), (-dy, p[1] - y0), (dy, y1 - p[1])):
        if abs(pk) < 1e-15:
            if qk < -1e-9:
                return None
            continue
        r = qk / pk
        if pk < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
    return (t0, t1) if t1 >= t0 - 1e-12 else None


def _contact_outside(points, rect, layer, landings):
    """A point where ``points`` touches ``rect`` (distance 0) outside every landing box on ``layer``, or None.

    Exact: every shared stretch of boundary is intersected with the landing boxes as intervals; any
    piece of positive length (or a touching point) not covered is reported."""
    pts = [tuple(map(float, q)) for q in points]
    box = [tuple(map(float, q)) for q in rect]
    boxes = [item['bbox'] for item in landings if item['layer'] == layer]

    def covered(pt):
        return any(b[0][0] - 1e-9 <= pt[0] <= b[1][0] + 1e-9 and b[0][1] - 1e-9 <= pt[1] <= b[1][1] + 1e-9 for b in boxes)
    for i in range(len(pts)):
        p, q = pts[i - 1], pts[i]
        length = math.hypot(q[0] - p[0], q[1] - p[1])
        for j in range(len(box)):
            r, s_ = box[j - 1], box[j]
            d, a, _b = _seg_closest(p, q, r, s_)
            if d > 1e-9:
                continue
            collinear = length > 0 and abs((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])) / length < 1e-9 and \
                abs((q[0] - p[0]) * (s_[1] - p[1]) - (q[1] - p[1]) * (s_[0] - p[0])) / length < 1e-9
            if not collinear:
                if not covered(a):
                    return [round(a[0], 4), round(a[1], 4)]
                continue
            ux, uy = (q[0] - p[0]) / length, (q[1] - p[1]) / length
            t0, t1 = sorted(((r[0] - p[0]) * ux + (r[1] - p[1]) * uy, (s_[0] - p[0]) * ux + (s_[1] - p[1]) * uy))
            lo, hi = max(0.0, t0), min(length, t1)
            if hi < lo - 1e-12:
                continue
            start, end = (p[0] + ux * lo, p[1] + uy * lo), (p[0] + ux * hi, p[1] + uy * hi)
            # Uncovered parts of [lo, hi]: subtract every landing box's interval on this stretch.
            spans = sorted(iv for iv in (_segment_in_box(start, end, b) for b in boxes) if iv)
            cursor = 0.0
            span_len = hi - lo
            for u0, u1 in spans + [(1.0 + 1e-12, 1.0 + 1e-12)]:
                if (u0 - cursor) * span_len > 1e-9 or (span_len <= 1e-12 and not spans):
                    t = (cursor + min(u0, 1.0)) / 2
                    pt = (start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t)
                    return [round(pt[0], 4), round(pt[1], 4)]
                cursor = max(cursor, u1)
                if cursor >= 1.0:
                    break
    return None


def _seg_closest(p, q, r, s):
    """Closest points (distance, a on pq, b on rs) of two segments (exact for non-crossing segments)."""
    def clamp(t):
        return 0.0 if t < 0 else 1.0 if t > 1 else t

    def on(a, b, pt):
        dx, dy = b[0] - a[0], b[1] - a[1]
        den = dx * dx + dy * dy
        t = clamp(((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / den) if den else 0.0
        return (a[0] + dx * t, a[1] + dy * t)
    best = None
    for a, b in ((p, on(r, s, p)), (q, on(r, s, q)), (on(p, q, r), r), (on(p, q, s), s)):
        d = math.hypot(a[0] - b[0], a[1] - b[1])
        if best is None or d < best[0]:
            best = (d, a, b)
    d1 = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    d2 = (q[0] - p[0]) * (s[1] - p[1]) - (q[1] - p[1]) * (s[0] - p[0])
    d3 = (s[0] - r[0]) * (p[1] - r[1]) - (s[1] - r[1]) * (p[0] - r[0])
    d4 = (s[0] - r[0]) * (q[1] - r[1]) - (s[1] - r[1]) * (q[0] - r[0])
    if d1 * d2 < 0 and d3 * d4 < 0:                       # proper crossing
        t = d3 / (d3 - d4)
        x = (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)
        return 0.0, x, x
    return best


def junction_notch(polygons, window, spacing, grid, step=None):
    """A gap narrower than ``spacing`` between metal edges of ``polygons`` (as a union) inside ``window``:
    (width um, [x, y]) of the narrowest one, or None.  Exact: every pair of boundary edges is
    measured by Euclidean distance (corner to corner included); a pair is a gap when the straight span between its
    closest points runs outside every polygon (a gap another shape covers is no gap) and both edges face it
    (outward normals towards each other, as a DRC space check measures).  ``step`` is ignored (kept
    for callers of the former raster check)."""
    import magconn
    (wx0, wy0), (wx1, wy1) = window
    shapes = [[tuple(map(float, q)) for q in poly] for poly in polygons if len(poly) >= 3]
    boxes = [magconn._bbox(p) for p in shapes]
    raw = []
    for k, pts in enumerate(shapes):
        ccw = magconn.area(pts) > 0
        for i in range(len(pts)):
            a, b = pts[i - 1], pts[i]
            if a == b:
                continue
            if max(a[0], b[0]) < wx0 - spacing or min(a[0], b[0]) > wx1 + spacing or \
                    max(a[1], b[1]) < wy0 - spacing or min(a[1], b[1]) > wy1 + spacing:
                continue
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            normal = ((b[1] - a[1]) / length, -(b[0] - a[0]) / length) if ccw else (-(b[1] - a[1]) / length, (b[0] - a[0]) / length)
            raw.append((k, a, b, normal, length))
    # Boundary of the union: every edge is split where other shapes' edges meet it, and a piece is kept only when
    # the metal side of it is not covered by another shape just outside (internal / abutting edges drop out).
    pieces = []
    for k, a, b, normal, length in raw:
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        cuts = {0.0, length}
        for k2, c, d_, _n2, _l2 in raw:
            if k2 == k:
                continue
            for pt in (c, d_):
                if abs((pt[0] - a[0]) * uy - (pt[1] - a[1]) * ux) < 1e-9:
                    t = (pt[0] - a[0]) * ux + (pt[1] - a[1]) * uy
                    if 0 < t < length:
                        cuts.add(t)
            dist, x1, _x2 = _seg_closest(a, b, c, d_)
            if dist < 1e-9:
                t = (x1[0] - a[0]) * ux + (x1[1] - a[1]) * uy
                if 0 < t < length:
                    cuts.add(t)
        ts = sorted(cuts)
        for t0, t1 in zip(ts, ts[1:]):
            if t1 - t0 < 1e-9:
                continue
            tm = (t0 + t1) / 2
            probe = (a[0] + ux * tm + normal[0] * 1e-4, a[1] + uy * tm + normal[1] * 1e-4)
            if any(k3 != k and bx[0] <= probe[0] <= bx[2] and bx[1] <= probe[1] <= bx[3] and
                   magconn.point_in(probe, shape, boundary=True) for k3, (bx, shape) in enumerate(zip(boxes, shapes))):
                continue
            pieces.append((normal, (a[0] + ux * t0, a[1] + uy * t0), (a[0] + ux * t1, a[1] + uy * t1)))
    # Contiguous collinear pieces with one outward side are one boundary edge (else the two ends of a straight
    # edge split by an abutting shape would measure against each other's neighbours).
    lines = {}
    for normal, p0, p1 in pieces:
        offset = normal[0] * p0[0] + normal[1] * p0[1]
        key = (round(normal[0], 6), round(normal[1], 6), round(offset, 6))
        ux, uy = -normal[1], normal[0]
        t0, t1 = sorted((p0[0] * ux + p0[1] * uy, p1[0] * ux + p1[1] * uy))
        lines.setdefault(key, (normal, []))[1].append((t0, t1))
    edges = []
    for (nx_, ny_, offset), (normal, spans) in lines.items():
        ux, uy = -normal[1], normal[0]
        merged = []
        for t0, t1 in sorted(spans):
            if merged and t0 <= merged[-1][1] + 1e-9:
                merged[-1][1] = max(merged[-1][1], t1)
            else:
                merged.append([t0, t1])
        for t0, t1 in merged:
            p0 = (normal[0] * offset + ux * t0, normal[1] * offset + uy * t0)
            p1 = (normal[0] * offset + ux * t1, normal[1] * offset + uy * t1)
            edges.append((None, p0, p1, (min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])), normal))
    limit = spacing - 1e-6

    def empty(pt):
        return not any(bx[0] - 1e-9 <= pt[0] <= bx[2] + 1e-9 and bx[1] - 1e-9 <= pt[1] <= bx[3] + 1e-9 and
                       magconn.point_in(pt, shape, boundary=True) for bx, shape in zip(boxes, shapes))
    found = None
    for i in range(len(edges)):
        ki, p, q, bi, ni = edges[i]
        for j in range(i + 1, len(edges)):
            kj, r, s_, bj, nj = edges[j]
            if bi[0] > bj[2] + limit or bj[0] > bi[2] + limit or bi[1] > bj[3] + limit or bj[1] > bi[3] + limit:
                continue
            d, a, b = _seg_closest(p, q, r, s_)
            if d <= 1e-6 or d >= limit or (found and d >= found[0]):
                continue
            # Only edges that face each other across the gap (outward normals towards the other edge) make a
            # spacing; a step's two parallel sides facing the same way do not.
            vx, vy = b[0] - a[0], b[1] - a[1]
            if ni[0] * vx + ni[1] * vy <= 1e-9 or -(nj[0] * vx + nj[1] * vy) <= 1e-9:
                continue
            mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            if not (wx0 <= mid[0] <= wx1 and wy0 <= mid[1] <= wy1):
                continue
            if all(empty((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)) for t in (0.02, 0.25, 0.5, 0.75, 0.98)):
                found = (d, mid)
    if found is None:
        return None
    return round(found[0], 3), [round(found[1][0], 3), round(found[1][1], 3)]


def add_pgs_riser(out, spec, technology, transform, errors, name):
    """The PGS_GND lead.  From the PGS centre a via stack PGS metal -> riser metal (a small
    landing, so the PGS arms are not joined into loops), then a riser on that metal (``layer`` of the
    spec, else the design's ground_route metal) along the coil axis to ``to`` (TOP frame: the lower edge of the GND
    ring's landing strip); the PGS pin moves to the riser end.  The stack from there to the ground ring is drawn by
    the TOP.  Returns the riser record (TOP frame)."""
    geometry = out['geometry']
    pgs = next((p for p in geometry['ports'] if p['name'] == 'GND_PGS'), None)
    if pgs is None:
        errors.append(_error('assembly_pgs_riser', '%s has no PGS (pgs_enabled) for a PGS_GND lead.' % name, name))
        return None
    layers = out['design']['layers']
    layer = spec.get('layer', 'M2')
    width = float(spec.get('width', 2.0))
    grid = drawing_grid(technology)
    most = geo._rule_number(next((row for row in technology.get('layers', []) if row['name'] == layer), {}), 'max_width')
    if most and width > most - 2 * grid:       # a wide run in the TOP's stack list must not make a lead above the rule
        width = math.floor((most - 2 * grid) / (2 * grid) + 1e-6) * 2 * grid
    end = transform.inverse_point(spec['to'])
    start = [0.0, 0.0]
    if abs(end[0]) > 1e-9 and abs(end[1]) > 1e-9:
        # A declared pin off the coil axis (e.g. x = 15 beside the CT lead): along the axis out of the coil first
        #, then across to the pin column outside the coil, then to the pin.
        extent = float((geometry.get('metrics') or {}).get('body_extent') or 0.0)
        out_y = math.copysign(math.ceil((extent + width) / grid) * grid, end[1])
        if abs(out_y) >= abs(end[1]):
            errors.append(_error('assembly_pgs_riser', '%s: the PGS_GND pin %s lies inside the coil outline; the lead must leave '
                                 'the coil along its axis first.' % (name, spec['to']), name))
            return None
        route = [start, [0.0, round(out_y, 9)], [end[0], round(out_y, 9)], end]
    else:
        route = [start, end]
    builder = geo.GeometryBuilder(out['design']['parameters'], layers, technology, dict(ok=True, errors=[], warnings=[], geometry=geometry))
    net = pgs['net']
    stack = builder.add_via_stack(start, layers['pgs'], layer, float(spec.get('via_width', 2.0)), 'pgs', net)
    path = builder.add_path(route, width, layer, 'pgs', net, feature='pgs_riser')
    if builder.errors or stack is None or not path.get('points'):
        errors.extend(dict(e, instance=name, message='%s: PGS_GND lead: %s' % (name, e.get('message'))) for e in builder.errors)
        return None
    last = route[-2]
    depth = min(float(spec.get('pin_length', 2.0)), abs(end[1] - last[1]) + abs(end[0] - last[0]))
    ux = (end[0] > last[0]) - (end[0] < last[0])
    uy = (end[1] > last[1]) - (end[1] < last[1])
    tip = [end[0] - ux * depth, end[1] - uy * depth]
    half = width / 2
    if ux:
        box = [[min(tip[0], end[0]), end[1] - half], [max(tip[0], end[0]), end[1] + half]]
    else:
        box = [[end[0] - half, min(tip[1], end[1])], [end[0] + half, max(tip[1], end[1])]]
    direction = 'right' if ux > 0 else 'left' if ux < 0 else 'top' if uy > 0 else 'bottom'
    geometry['ports'] = [p for p in geometry['ports'] if p is not pgs]
    declared = [_inverse_box_t(transform, b) for b in spec.get('pin_boxes') or []]
    if declared:
        # the PGS_GND pin is the declared box; the lead must cover it completely.
        lead = [q for q in geometry['polygons'] if q.get('feature') == 'pgs_riser']
        for b in declared:
            covered, _used = geo.rect_coverage([b[0][0], b[0][1], b[1][0], b[1][1]], [q['points'] for q in lead])
            if not covered:
                errors.append(_error('assembly_pgs_riser', '%s: the PGS_GND lead does not cover the declared pin box %s.'
                                     % (name, transform.box(b)), name))
                return None
            geometry['ports'].append(dict(pgs, layer=layer, bbox=b, access_direction=direction, part='pgs', riser=True,
                                          declared_bbox=True))
    else:
        geometry['ports'].append(dict(pgs, layer=layer, bbox=box, access_direction=direction, part='pgs', riser=True))
    return dict(layer=layer, width=width, start=transform.point(start), end=transform.point(end),
                route=[transform.point(p) for p in route], length_um=abs(end[0]) + abs(end[1]), via_stack=[layers['pgs'], layer],
                pin_boxes=[transform.box(b) for b in declared])


def convex_ok(points):
    """True for a convex polygon (the riser is a rectangle; clip_convex needs a convex window)."""
    signs = set()
    n = len(points)
    for i in range(n):
        a, b, c = points[i], points[(i + 1) % n], points[(i + 2) % n]
        cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        if abs(cross) > 1e-12:
            signs.add(cross > 0)
    return len(signs) <= 1


def _extension_record(overrides, drawn):
    legs = {leg: dict(extended_um=spec['extended_um'], length_um=round(drawn[leg]['length'], 6))
            for leg, spec in overrides.items() if 'extended_um' in spec and leg in drawn}
    return dict(extended=True, method='signal legs lengthened at their free end; TAP leads unchanged', legs=legs) if legs else None


def _parallel_bridge(leg, path, width, geometry):
    """For a redrawn leg whose first segment runs parallel (axis-aligned) to the generated stub: how much of the stub
    to keep (root to the coil outline) and the junction rectangle (leg width, from the root to the leg start)."""
    line = leg['centerline']
    (sx, sy), (ex, ey) = line[-2], line[-1]
    (ax, ay), (bx, by) = path[0], path[1]
    vertical = abs(ex - sx) < 1e-9 and abs(bx - ax) < 1e-9
    horizontal = abs(ey - sy) < 1e-9 and abs(by - ay) < 1e-9
    if not (vertical or horizontal):
        return None
    if vertical and (ey - sy) * (by - ay) <= 0 or horizontal and (ex - sx) * (bx - ax) <= 0:
        return None
    body = [p for poly in geometry['polygons'] if poly.get('layer') == leg['layer'] and poly.get('part') not in COIL_EXCLUDED_PARTS
            and poly.get('feature') not in COIL_EXCLUDED_FEATURES for p in poly['points']]
    if not body:
        return None
    half = width / 2
    axis = 1 if vertical else 0
    sign = (1 if by > ay else -1) if vertical else (1 if bx > ax else -1)
    start = path[0][axis]
    edge = (min if sign < 0 else max)(p[axis] for p in body)
    if (start - edge) * sign < -1e-9:                      # the leg starts inside the coil outline: no bridge needed
        return None
    # the stub is kept along its centre line up to where it leaves the coil outline (an L-shaped
    # generated leg runs across first), and the junction rectangle reaches back INTO that kept stub, so it has a
    # positive-area overlap with both the stub and the new leg.
    keep = _along_to(line, axis, edge, sign)
    exit_w = float(leg['width'])
    reach = start + sign * half                            # into the leg by half its width: a real junction
    if len(line) == 2:
        back = line[0][axis]                               # straight generated leg: from its root (unchanged)
    else:
        back = edge - sign * min(exit_w, width) / 2        # bent generated leg: into the kept stub's last segment
    lo, hi = sorted((back, reach))
    if vertical:
        fill = [[ax - half, lo], [ax + half, hi]]
    else:
        fill = [[lo, ay - half], [hi, ay + half]]
    return dict(keep=keep, fill=fill)


def _along_to(line, axis, value, sign):
    """Distance along ``line`` (from its first point) to where coordinate ``axis`` first reaches ``value`` going in
    direction ``sign``; the full length when it never does."""
    walked = 0.0
    if (line[0][axis] - value) * sign >= -1e-9:
        return 0.0
    for a, b in zip(line, line[1:]):
        span = math.hypot(b[0] - a[0], b[1] - a[1])
        if (b[axis] - value) * sign >= -1e-9 and abs(b[axis] - a[axis]) > 1e-12:
            return walked + span * (value - a[axis]) / (b[axis] - a[axis])
        walked += span
    return walked


def _transition_fill(stubs, line, width):
    """Envelope rectangle of the kept stub and the start of an axis-parallel redrawn leg, or None."""
    if not stubs or len(line) < 2:
        return None
    (ax, ay), (bx, by) = line[0], line[1]
    if abs(ax - bx) > 1e-9 and abs(ay - by) > 1e-9:
        return None
    pts = [p for poly in stubs for p in poly['points']]
    sx0, sy0, sx1, sy1 = min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)
    half = width / 2
    if abs(ax - bx) <= 1e-9:            # vertical leg: widen across x over the stub's y range
        lx0, lx1 = ax - half, ax + half
        if lx0 >= sx0 - 1e-9 and lx1 <= sx1 + 1e-9:
            return None
        return [[min(sx0, lx0), sy0], [max(sx1, lx1), sy1]]
    ly0, ly1 = ay - half, ay + half
    if ly0 >= sy0 - 1e-9 and ly1 <= sy1 + 1e-9:
        return None
    return [[sx0, min(sy0, ly0)], [sx1, max(sy1, ly1)]]


def _truncate(line, keep, grid):
    """The first ``keep`` um of a centreline (from its first point), end snapped to the grid."""
    out, walked = [list(line[0])], 0.0
    for a, b in zip(line, line[1:]):
        span = math.hypot(b[0] - a[0], b[1] - a[1])
        if walked + span >= keep - 1e-9:
            t = (keep - walked) / span if span else 0.0
            out.append([round(round((a[0] + (b[0] - a[0]) * t) / grid) * grid, 9), round(round((a[1] + (b[1] - a[1]) * t) / grid) * grid, 9)])
            return [p for i, p in enumerate(out) if i == 0 or p != out[i - 1]]
        out.append(list(b))
        walked += span
    return out


def _root_transition(path, width, leg, stubs, grid, max_bridge=0.0):
    """How the redrawn leg meets the kept stub (shared area of the actual metal); with ``max_bridge`` > 0 the
    first segment may be extended back into the stub by at most that much (else assembly_leg_disconnected)."""
    stub_line = leg['centerline']
    (sx, sy), (ex, ey) = stub_line[-2], stub_line[-1]
    span = math.hypot(ex - sx, ey - sy) or 1.0
    ux, uy = (ex - sx) / span, (ey - sy) / span
    # Lateral offset of the new leg's start from the stub centre line, across the stub direction.
    lateral = (path[0][0] - ex) * -uy + (path[0][1] - ey) * ux
    out = dict(stub_width_um=leg['width'], leg_width_um=width, lateral_offset_um=round(lateral, 6), root_bridge_um=0.0,
               stub_end=[ex, ey], path_start=list(path[0]))
    def overlap(points):
        half = width / 2
        (ax, ay), (bx, by) = points[0], points[1]
        seg = math.hypot(bx - ax, by - ay) or 1.0
        nx, ny = -(by - ay) / seg * half, (bx - ax) / seg * half
        strip = [[ax + nx, ay + ny], [bx + nx, by + ny], [bx - nx, by - ny], [ax - nx, ay - ny]]
        return sum(shared_area(p['points'], strip) if len(p['points']) >= 3 else 0.0 for p in stubs)
    if overlap(path) > AREA_EPS:
        out['path'] = path
        return out
    # Behind the start along the first segment (towards the coil): how far until the strip enters the stub.
    (ax, ay), (bx, by) = path[0], path[1]
    seg = math.hypot(bx - ax, by - ay) or 1.0
    vx, vy = (ax - bx) / seg, (ay - by) / seg
    step, moved = grid * 20, 0.0
    while moved < max_bridge - 1e-9:
        moved += step
        start = [round(round((ax + vx * moved) / grid) * grid, 9), round(round((ay + vy * moved) / grid) * grid, 9)]
        if overlap([start, path[0]]) >= min(width, leg['width']) ** 2 / 2:      # a real junction, not a sliver
            out['root_bridge_um'] = round(moved, 6)
            out['path'] = [start] + path[1:]
            return out
    out['error'] = ('the leg path does not overlap the coil-side stub (start %.3f um across, generated leg end %s; '
                    'root bridge allowed: %.3g um): the interface root does not match this coil'
                    % (lateral, [ex, ey], max_bridge))
    return out


def _over_coil(poly, geometry, leg, width):
    """Area of the redrawn leg over coil metal of its layer other than its own stub (a leg crossing the winding)."""
    line = poly.get('centerline') or []
    half = width / 2

    def sections(path):
        strips = []
        for a, b in zip(path, path[1:]):
            seg = math.hypot(b[0] - a[0], b[1] - a[1])
            if seg <= 1e-9:
                continue
            nx, ny = -(b[1] - a[1]) / seg * half, (b[0] - a[0]) / seg * half
            strips.append([[a[0] + nx, a[1] + ny], [b[0] + nx, b[1] + ny],
                           [b[0] - nx, b[1] - ny], [a[0] - nx, a[1] - ny]])
        return strips

    full = sections(line)
    # Exempt only the one-width root segment on its own winding. A tessellated bend can
    # cover that segment with several polygons, so subtracting one area double-counts it.
    beyond_root = sections(_trim(line, width))
    total = 0.0
    for other in geometry['polygons']:
        if other is poly or other.get('layer') != leg['layer'] or other.get('feature') in ('leg_stub', 'assembly_leg', 'leg_transition') \
                or other.get('part') in ('legs', 'tap') or len(other['points']) < 3:
            continue
        for strip in (beyond_root if other.get('net') == leg['net'] else full):
            total += shared_area(other['points'], strip)
    return total


def _declared_port(leg, pin, box, geometry, grid):
    """A pin drawn exactly on its declared rectangle, which must lie on the leg's metal."""
    box = [[round(round(v / grid) * grid, 9) for v in box[0]], [round(round(v / grid) * grid, 9) for v in box[1]]]
    # Only the metal of the declared leg (its redrawn path and stub, or the generated leg): a rectangle on
    # another leg of the same net is not accepted.
    def own(poly):
        if poly['layer'] != leg['layer'] or poly.get('net') != leg['net']:
            return False
        if poly.get('leg') == leg['id'] and poly.get('feature') in ('assembly_leg', 'leg_stub', 'leg_transition'):
            return True
        line = poly.get('centerline')
        return not leg.get('overridden') and bool(line) and (_same_line(line, leg['centerline']) or _same_line(line[::-1], leg['centerline']))
    metal = [poly['points'] for poly in geometry['polygons'] if own(poly)]
    covered, _used = geo.rect_coverage([box[0][0], box[0][1], box[1][0], box[1][1]], metal)
    if not covered:
        return None, _error('assembly_pin_off_metal', 'Pin %s rectangle %s is not fully on the %s metal of leg %s.'
                            % (pin['name'], box, leg['layer'], leg['id']), part='legs')
    centre = [(box[0][0] + box[1][0]) / 2, (box[0][1] + box[1][1]) / 2]
    from_root, offset, beyond = leg_pins.project(leg, centre)
    line = leg['centerline']
    # Along-leg length of the rectangle: the extent along the segment the centre projects onto.
    seg = None
    walked = 0.0
    for a, b in zip(line, line[1:]):
        span = math.hypot(b[0] - a[0], b[1] - a[1])
        if walked - 1e-9 <= from_root <= walked + span + 1e-9:
            seg = (a, b)
            break
        walked += span
    a, b = seg or (line[-2], line[-1])
    vertical = abs(b[0] - a[0]) < abs(b[1] - a[1])
    along = (box[1][1] - box[0][1]) if vertical else (box[1][0] - box[0][0])
    start = max(0.0, leg['length'] - from_root - along / 2)
    contact = pin.get('contact')
    if contact == 'edge' and start > 2 * grid:
        return None, _error('leg_pin_edge_contact', 'Pin %s has an edge contact but is not at the free end of leg %s.'
                            % (pin['name'], leg['id']), part='legs')
    ux, uy = b[0] - a[0], b[1] - a[1]
    # Access faces the free end (the segment runs root -> free end).
    direction = ('internal' if contact == 'bottom' else
                 ('right' if ux > 0 else 'left') if not vertical else ('top' if uy > 0 else 'bottom'))
    default = leg['default_port']
    port = dict(name=pin['name'], layer=leg['layer'], bbox=box, net=leg['net'], part=leg['part'],
                kind='tap' if leg['kind'] == 'tap' else 'signal', winding=None, endpoint=None,
                access_direction=direction, leg=leg['id'], leg_ratio=round(start / leg['length'], 9) if leg['length'] else 0.0,
                leg_distance=round(start, 9), custom_leg_pin=True, position_mode='bbox', leg_from_root=round(from_root, 6),
                declared_bbox=True)
    if contact is not None:
        port.update(contact=contact, emx_contact=contact)
    return port, None


def assembly_inputs_hash(assembly):
    """Hash of every assembly input that shapes the EM geometry apart from the magnet designs: placements,
    connection points / rectangles, redrawn legs, PGS_GND leads and their pin boxes, rings, constraints and options."""
    keep = ('name', 'origin', 'orientation', 'leg_pins', 'legs', 'pgs_riser', 'pgs_check_boxes', 'extend_legs')
    extra = dict(interface_constraints=assembly.get('interface_constraints'))
    options = _normalize_options(assembly.get('options'), [])
    constraints = _normalize_constraints(assembly.get('constraints', 'contract' if options['contract'] else None), [])
    def row(instance):
        out = {k: instance.get(k) for k in keep}
        out['origin'] = [float(v) for v in instance.get('origin') or [0, 0]]
        out['orientation'] = instance.get('orientation') or 'R0'
        if instance.get('leg_branches'):
            out['leg_branches'] = instance['leg_branches']
        return out
    if assembly.get('joined'):                      # only then: the hash of every other assembly stays what it was
        extra['joined'] = passive_join.groups(assembly['joined'])
    return digest(dict(extra, instances=[row(i) for i in assembly.get('instances') or []],
                       rings=ring_inputs(assembly), constraints=constraints, options=options))


def connection_points(instances):
    """Declared connection points (at_top rows) of an assembly, canonical for the EM fingerprint."""
    rows = []
    for instance in instances:
        for leg, pins in (instance.get('leg_pins') or {}).items():
            for pin in pins if isinstance(pins, list) else []:
                if pin.get('at_top') is None:
                    continue
                rows.append(dict(name=pin['name'], magnet=instance.get('name'), leg=leg, at=[float(v) for v in pin['at_top']],
                                 layer=pin.get('layer'), contact=pin.get('contact'), length=float(pin.get('length', 1.0)),
                                 bbox=pin.get('bbox_top')))
    return sorted(rows, key=lambda row: (row['name'], json.dumps(row.get('bbox'))))


def em_contract(signals, grounds, protocol, return_map, bottom, shared=None):
    out = dict(signals=list(signals), grounds=list(grounds), protocol=protocol,
               return_map=dict(sorted((return_map or {}).items())) or None, bottom=sorted(bottom))
    if shared:
        # a declared shared-ground whitelist is part of the EM inputs (absent when none: unchanged hashes).
        out['shared_ground_conductors'] = [sorted(g) for g in sorted(shared)]
    return out


def em_shared(em):
    """The shared ground conductors of an EM view, read from its geometry (bound to the written EM cell by em_hash)."""
    return list(((em.get('geometry') or {}).get('metrics') or {}).get('shared_conductors') or [])


def em_fingerprint(passive_hash, rings_hash, points, contract):
    """The EM input fingerprint: Passive_TOP geometry as written, context rings,
    connection points, port order, grounds, protocol and port types.  Canonical sha256 (``digest``).
    The same function is used when extracting (from the job), when writing the interface and in em_status."""
    return digest(dict(passive=passive_hash, rings=rings_hash, points=points, ports=contract))


def result_fingerprint(result):
    em = result['em']
    return em_fingerprint(result['geometry_hash'], result.get('ring_hash'), result['points'],
                          em_contract(em['signals'], em['grounds'], em['protocol'], em.get('return_map'), em['bottom'],
                                      em_shared(em)))


def _declared(instance):
    """Pin names the assembly declares for an instance (its own leg_pins rows)."""
    return {pin.get('name') for pins in (instance.get('leg_pins') or {}).values() if isinstance(pins, list) for pin in pins}


def assemble(assembly, technology, flux_api=None):
    """Merged Passive_TOP geometry, pins and per-instance hashes (no Virtuoso, no EMX)."""
    if flux_api is None:
        import flux_api
    errors, warnings = [], []
    result = dict(schema=RESULT_SCHEMA, ok=False, errors=errors, warnings=warnings, units={'length': 'um'})
    if not isinstance(assembly, dict):
        errors.append(_error('assembly_invalid', 'The assembly must be an object.'))
        return result
    if assembly.get('schema') not in (None, SCHEMA):
        errors.append(_error('assembly_invalid', 'Unsupported assembly schema %r.' % assembly.get('schema')))
        return result
    entry = flux_api._technology_entry(technology)
    tech = entry['_tech']
    grid = drawing_grid(tech)
    result['grid'] = grid
    result['technology'] = entry.get('technology') or tech.get('technology')
    cell = assembly.get('cell')
    if cell is not None and (not isinstance(cell, str) or not NAME.fullmatch(cell)):
        errors.append(_error('assembly_invalid', 'cell must be a cell-style name.'))
    result['cell'] = cell
    options = _normalize_options(assembly.get('options'), errors)
    result['options'] = options
    constraints = _normalize_constraints(assembly.get('constraints', 'contract' if options['contract'] else None), errors)
    _contract_leg_layers(constraints, tech, options['contract'] or assembly.get('constraints') == 'contract', warnings)
    warnings.extend(copy.deepcopy(assembly.get('interface_warnings') or []))
    result['constraints'] = constraints
    instances = assembly.get('instances')
    if not isinstance(instances, list) or not instances:
        errors.append(_error('assembly_invalid', 'instances must be a non-empty list.'))
        return result
    names = [item.get('name') if isinstance(item, dict) else None for item in instances]
    for name in names:
        if not isinstance(name, str) or not NAME.fullmatch(name):
            errors.append(_error('assembly_instance_name', 'Instance names must be pin-style names (%r).' % (name,)))
    for name in sorted({n for n in names if isinstance(n, str) and names.count(n) > 1}):
        errors.append(_error('assembly_instance_name', 'Instance name %s is used twice.' % name, name))
    if errors:
        return result
    rings = build_rings(ring_inputs(assembly), grid, errors, merged_pins=options['ring_pins'] == 'merged')
    ring = next((r for r in rings if r['record']['role'] == 'gnd'), None)
    if options['reference'] == 'local' and ring is None and not errors:
        errors.append(_error('assembly_option', 'reference "local" needs a GND ring (role gnd).'))
    try:
        joined = passive_join.groups(assembly.get('joined'))
    except ValueError as exc:
        errors.append(_error('assembly_joined', 'joined: %s.' % exc))
        return result
    for group in joined:
        for magnet, _terminal in group['terminals']:
            if magnet not in names:
                errors.append(_error('assembly_joined', 'The joined net %s names an unknown magnet %s.' % (group['net'], magnet)))
    polygons, vias, ports, records = [], [], [], []
    for instance in instances:
        name = instance['name']
        orientation = instance.get('orientation', 'R0')
        origin = instance.get('origin', [0, 0])
        if orientation not in ORIENTATIONS:
            errors.append(_error('assembly_orientation', 'Orientation %r of %s is not one of %s.'
                                 % (orientation, name, ', '.join(ORIENTATIONS)), name))
            continue
        if (not isinstance(origin, (list, tuple)) or len(origin) != 2 or
                any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in origin)
                or not all(_on_grid(float(v), grid) for v in origin)):
            errors.append(_error('assembly_origin', 'Origin of %s must be [x, y] on the %g um drawing grid.' % (name, grid), name))
            continue
        transform = Transform(origin, orientation)
        design = copy.deepcopy(instance.get('design'))
        if not isinstance(design, dict):
            errors.append(_error('assembly_invalid', 'Instance %s needs a Flux design.' % name, name))
            continue
        overrides = {}
        for leg_id, spec in (instance.get('legs') or {}).items():
            if not isinstance(spec, dict) or not isinstance(spec.get('path'), list):
                errors.append(_error('assembly_leg_override', '%s: legs.%s needs a path [[x, y], ...].' % (name, leg_id), name))
                continue
            overrides[leg_id] = dict(spec, path=[transform.inverse_point(p) for p in spec['path']])
        out = None
        drawn = None
        replay = {'recorded_tap_landings': instance['recorded_tap_landings']} if instance.get('recorded_tap_landings') else {}
        for _attempt in range(4):
            direct = _direct_rows(dict(instance, legs=overrides), transform, options['contract'])
            layout = _instance_layout(instance, transform, errors, contract=options['contract'],
                                      direct_legs=direct_legs(dict(instance, legs=overrides)))
            if layout is not None:
                design['leg_pins'] = layout
            with leg_pins.contacts_as_given():
                out = flux_api.generate(design, technology, **replay)
            trial = []
            if out.get('ok'):
                drawn = apply_leg_overrides(out, overrides, direct, tech, grid, trial, name, [
                    dict(b, path=[transform.inverse_point(p) for p in b['path_um']]) for b in instance.get('leg_branches') or []])
            found_errors = (out.get('errors') or []) + trial
            # Pins past a free end ask for a longer leg, whether leg_pins placed them (generate) or the assembly did
            # (a leg with declared rectangles or a redrawn leg).
            need = leg_pins.extension_requests(found_errors) if instance.get('extend_legs') else {}
            if not need or any(e.get('code') != 'leg_pin_beyond_leg' for e in found_errors):
                break
            # Lengthen only the signal legs that need it, at their free end beyond the farthest pin; TAP / CT
            # leads keep their length.
            plain = flux_api.generate(dict(design, leg_pins=None), technology, **replay)
            found = {leg['id']: leg for leg in leg_pins.legs(plain.get('geometry') or {}, plain.get('grid') or grid)}
            for leg_id, extra in need.items():
                leg = found.get(leg_id)
                if leg is None or leg['part'] != 'legs':
                    trial.append(_error('assembly_leg_extension', '%s: leg %s cannot be lengthened (TAP leads keep their '
                                        'length).' % (name, leg_id), name))
                    continue
                current = overrides.get(leg_id)
                line = [list(p) for p in (current['path'] if current else leg['centerline'])]
                (ax, ay), (bx, by) = line[-2], line[-1]
                span = math.hypot(bx - ax, by - ay)
                line[-1] = [round(bx + (bx - ax) / span * extra, 9), round(by + (by - ay) / span * extra, 9)]
                overrides[leg_id] = dict(current or {}, path=line, width=(current or {}).get('width') or leg['width'],
                                         extended_um=round((current or {}).get('extended_um', 0.0) + extra, 9))
            if any(e['code'] == 'assembly_leg_extension' for e in trial):
                break
        if not out.get('ok'):
            for error in out.get('errors', []):
                errors.append(dict(error, instance=name, message='%s: %s' % (name, error.get('message'))))
            continue
        errors.extend(trial)
        riser = add_pgs_riser(out, instance['pgs_riser'], tech, transform, errors, name) if instance.get('pgs_riser') else None
        if riser:
            lead = next(q for q in out['geometry']['polygons'] if q.get('feature') == 'pgs_riser')
            under = sum(shared_area(q['points'], lead['points']) for q in out['geometry']['polygons']
                        if q.get('part') == 'tap' and len(q['points']) >= 3 and convex_ok(lead['points']))
            if under > AREA_EPS:
                warnings.append(_error('assembly_pgs_riser_under_ct', '%s: the PGS_GND lead runs under the CT lead over %.1f um^2 '
                                       '(other metal, no contact).' % (name, under), name, area_um2=round(under, 3)))
            layers = {riser['layer']}
            check = dict(polygons=[q for q in out['geometry']['polygons'] if q['layer'] in layers], vias=[], ports=[], metrics={})
            found, _components = geo.validate_geometry(check, tech, expected_windings=[], rule_policy='warn', warnings=[])
            errors.extend(dict(e, instance=name, message='%s: PGS_GND lead: %s' % (name, e.get('message'))) for e in found)
        if errors:
            continue
        _check_absolute_pins(dict(instance, name=name), transform, out, errors, options['point_tolerance_um'])
        no_connect = []
        if options['contract']:
            # Contract section 2: the signal ports are exactly the declared connection points; an undeclared
            # default pin (L1, CTAP, ...) is not a Passive_TOP pin and does not enter EM (no-connect).
            declared = _declared(instance) | passive_join.pins(joined, name, out['model'])
            kept = []
            for port in out['geometry'].get('ports', []):
                if port['name'] in declared or port.get('kind') == 'ground' or port['name'] in GROUND_DEFAULTS:
                    kept.append(port)
                elif port['name'] not in no_connect:
                    no_connect.append(port['name'])
            out['geometry']['ports'] = kept
        for warning in out.get('warnings', []):
            if warning.get('code') in ('pdk_spacing_tables', 'signoff_required'):
                if warning not in warnings:
                    warnings.append(warning)
            else:
                warnings.append(dict(warning, instance=name, message='%s: %s' % (name, warning.get('message'))))
        if ring is not None and out['design']['parameters'].get('ring_enabled'):
            warnings.append(_error('assembly_design_ring', '%s draws its own ground ring inside the assembly ring; '
                                   'set ring_enabled false unless both are intended.' % name, name))
        if options['pgs_ground'] == 'ring' and (out.get('metrics') or {}).get('pgs_connect_ring'):
            warnings.append(_error('assembly_pgs_design_ring', '%s routes its PGS to its own ring (pgs_connect_ring); '
                                   'that path is kept.' % name, name))
        placed = _place(name, out, transform, options, errors, warnings)
        polygons += placed[0]
        vias += placed[1]
        ports += placed[2]
        local_hash = digest(out['geometry'])
        placed_hash = digest(dict(polygons=placed[0], vias=placed[1], ports=placed[2]))
        records.append(dict(name=name, model=out['model'], origin=[float(origin[0]), float(origin[1])], orientation=orientation,
                            design=out['design'], structure_options=out.get('structure_options'),
                            leg_extension=_extension_record(overrides, drawn), geometry_hash=local_hash, placed_hash=placed_hash,
                            local_bounds=out.get('bounds'), bounds=_bounds(placed[0]),
                            coil_bounds=winding_bounds(out['geometry'], transform) or coil_bounds(placed[0]),
                            legs=_legs_frame(out['design'], technology, transform, flux_api, out.get('metrics'), drawn),
                            pins=[], no_connect=no_connect, pgs_riser=riser,
                            tap_ratios=out.get('tap_ratios') or {},
                            **({'shield_extents': out['shield_extents']} if (out.get('metrics') or {}).get('auto_extents') else {}),
                            center_tap=bool(out['design']['parameters'].get('center_tap') or
                                            out['design']['parameters'].get('primary_center_tap') or
                                            out['design']['parameters'].get('secondary_center_tap'))))
    if joined and not errors:
        for group in joined:
            group['terminals'] = [[m, passive_registry_leg(records, m, t)] for m, t in group['terminals']]
        ports, result['joined'] = passive_join.draw(joined, polygons, vias, ports, tech,
                                                    lambda code, message: errors.append(_error(code, message)))
    shared = set(options.get('shared_ground_nets') or [])
    instance_nets = {item['net'] for item in polygons + ports if item.get('instance')}
    instance_pins = {port['name'] for port in ports if port.get('instance')}
    ring_nets = {}
    for made in rings:
        for name in {made['record']['net'], made['record']['pin']}:
            if name in shared:
                continue
            if name in instance_nets or name in instance_pins:
                errors.append(_error('assembly_net_alias', 'The %s ring net/pin %s is also a net or pin of a magnetic; OA would '
                                     'join them.  Use another name or list it in options.shared_ground_nets.'
                                     % (made['record']['role'], name), part='ring'))
        ring_nets.setdefault(made['record']['net'], []).append(made['record']['role'])
    for net, roles in ring_nets.items():
        if len(roles) > 1 and options['ring_pins'] != 'merged' and net not in shared:
            errors.append(_error('assembly_net_alias', 'Rings %s share the net %s; OA would join them.' % (', '.join(roles), net),
                                 part='ring'))
    for made in rings:
        polygons += made['polygons']
        ports += made['ports']
    if errors:
        return result
    # Pin names: unique over the cell; repeated only inside one instance (one terminal there).
    owners = {}
    for port in ports:
        owners.setdefault(port['name'], set()).add(port.get('instance'))
    for name, who in sorted(owners.items()):
        rings_of = {p.get('ring_role') for p in ports if p['name'] == name and p.get('ring_role')}
        if len(rings_of) > 1 and options['ring_pins'] != 'merged':
            errors.append(_error('assembly_pin_conflict', 'Rings %s share the pin name %s; use ring_pins merged or distinct pins.'
                                 % (', '.join(sorted(rings_of)), name)))
        if len(who) > 1 and not (name == 'PGS_GND' and options['pgs_pins'] == 'merged') and len(rings_of) <= 1:
            errors.append(_error('assembly_pin_conflict', 'Pin name %s is used by %s; pin names must be unique in the cell.'
                                 % (name, ', '.join(sorted(str(w or 'ring') for w in who)))))
        nets = {port['net'] for port in ports if port['name'] == name}
        if len(nets) > 1 and not errors:
            errors.append(_error('assembly_pin_conflict', 'Pin name %s joins separate nets %s.' % (name, ', '.join(sorted(nets)))))
    # Ring enclosure and instance overlaps.
    for made in rings:
        if not made['record']['encloses']:
            continue
        (ix0, iy0), (ix1, iy1) = made['record']['inner']
        for record in records:
            (bx0, by0), (bx1, by1) = record['bounds']
            if bx0 < ix0 - 1e-9 or by0 < iy0 - 1e-9 or bx1 > ix1 + 1e-9 or by1 > iy1 + 1e-9:
                errors.append(_error('assembly_ring_enclosure', '%s (bounds %s) is not inside the %s ring opening %s.'
                                     % (record['name'], record['bounds'], made['record']['role'], made['record']['inner']),
                                     record['name'], part='ring'))
    for i, a in enumerate(records):
        for b in records[i + 1:]:
            (ax0, ay0), (ax1, ay1) = a['bounds']
            (bx0, by0), (bx1, by1) = b['bounds']
            if min(ax1, bx1) > max(ax0, bx0) and min(ay1, by1) > max(ay0, by0):
                warnings.append(_error('assembly_bounds_overlap', 'The bounding boxes of %s and %s overlap; shapes are checked '
                                       'layer by layer.' % (a['name'], b['name'])))
    if options['check_spacing']:
        found, _unused = check_clearance(polygons, vias, tech)
        errors.extend(found)
    errors.extend(check_widths(polygons, tech))
    for box in [b for inst in instances for b in (((inst.get('pgs_riser') or {}).get('check_boxes') or [])
                                                  + (inst.get('pgs_check_boxes') or []))]:
        # every PGS_GND pin the TOP declares must be met by a PGS_GND pin of the assembly.
        hit = sum(shared_area(_rect_points(p['bbox']), _rect_points(box['bbox'])) for p in ports
                  if p.get('role') == 'pgs' and p['layer'] == box['layer'])
        if hit <= AREA_EPS:
            errors.append(_error('assembly_pgs_pin_mismatch', 'No PGS_GND pin of Passive_TOP meets the TOP declaration %s on %s; '
                                 'the TOP cannot connect the PGS.' % (box['bbox'], box['layer']), part='pgs'))
    # Connection-point rectangles only: a PGS_GND pin box is no exemption from the keep-outs.
    landings = [dict(layer=port['layer'], bbox=port['bbox'], name=port.get('name'), instance=port.get('instance'),
                     leg=port.get('leg')) for port in ports if port.get('declared_bbox') and port.get('role') != 'pgs']
    if constraints.get('contact_regions'):
        for landing in landings:
            box = landing['bbox']
            areas = [_rect_points(c['bbox']) for c in constraints['contact_regions']
                     if all(c.get(k) == landing[k] for k in ('layer', 'name', 'instance', 'leg'))]
            if not geo.rect_coverage([*box[0], *box[1]], areas)[0]:
                errors.append(_error('assembly_contact_region', 'Pin %s is outside its physical contact region.'
                                     % landing['name'], landing['instance']))
        landings = constraints['contact_regions']
    found, notes = check_constraints(records, polygons, vias, dict(constraints, _landings=landings,
                                     _rules={layer['name']: layer for layer in tech.get('layers', [])}), grid)
    errors.extend(found)
    warnings.extend(notes)
    # real-metal connectivity of the magnetics (union of the actual polygons + via overlap), independent
    # of how the legs and junctions were drawn: one component per winding, every pin on it.
    import magconn
    connectivity = magconn.check_geometry(dict(polygons=[q for q in polygons if q.get('instance')],
                                               vias=[v for v in vias if v.get('instance')],
                                               ports=[q for q in ports if q.get('instance')]), method='flux-exact')
    result['connectivity'] = dict(source='assembly geometry', **{k: v for k, v in connectivity.items() if k != 'pins'})
    for row in result.get('joined') or []:           # the proof for a comparison that sees Passive_TOP as a black box
        row['connected'] = (connectivity.get('nets') or {}).get(row['net'], {}).get('components') == 1
    if not connectivity['ok']:
        errors.append(_error('assembly_winding_disconnected', 'Real-metal connectivity: %s.' % '; '.join(connectivity['problems'][:4]),
                             problems=connectivity['problems']))
    if options['report_conflicts']:
        # Pre-assembly: placement conflicts with rings / Active are listed, the geometry is still produced.
        def conflict(error):
            return error['code'] in CONFLICT_CODES or (
                error['code'] in ('assembly_short', 'assembly_spacing') and 'ring' in str(error.get('owners', '')))
        result['conflicts'] = [e for e in errors if conflict(e)]
        errors[:] = [e for e in errors if not conflict(e)]
    if errors:
        return result
    # Passive_TOP holds the magnetics only; the rings are EM context of a separate EM cell.
    ring_polygons = [poly for poly in polygons if not poly.get('instance')]
    ring_ports = [port for port in ports if not port.get('instance')]
    polygons = [poly for poly in polygons if poly.get('instance')]
    ports = [port for port in ports if port.get('instance')]
    for port in ports:
        if port.get('role') == 'pgs' and options['pgs_ground'] == 'port':
            port['kind'] = 'signal'
    # Port order: pins in instance order; Passive_TOP grounds (PGS) follow the signals.
    grounds, signals = [], []
    for port in ports:
        target = grounds if port['kind'] == 'ground' else signals
        if port['name'] not in target:
            target.append(port['name'])
    pins = []
    for port in ports:
        (x0, y0), (x1, y1) = port['bbox']
        pin = dict(name=port['name'], net=port['net'], layer=port['layer'], purpose='drawing', bbox=port['bbox'],
                   center=[round((x0 + x1) / 2, 9), round((y0 + y1) / 2, 9)], access_direction=port.get('access_direction'),
                   kind=port.get('kind'), role=port.get('role'), instance=port.get('instance'), leg=port.get('leg'),
                   source_name=port.get('source_name', port['name']), contact=port.get('contact'),
                   from_root_um=port.get('leg_from_root'), driven=port['name'] in signals)
        pins.append(pin)
        record = next((r for r in records if r['name'] == port.get('instance')), None)
        if record is not None and pin['name'] not in record['pins']:
            record['pins'].append(pin['name'])
    pins.sort(key=lambda pin: (0, signals.index(pin['name'])) if pin['name'] in signals else (1, grounds.index(pin['name'])))
    merged = dict(polygons=polygons, vias=vias, ports=ports, bounds=_bounds(polygons),
                  metrics=dict(assembly=True, instances=[r['name'] for r in records], expected_windings=[]))
    records_ = [made['record'] for made in rings]
    result.update(ok=True, instances=records, ring=ring['record'] if ring else None, rings=records_,
                  ring_hash=ring_hash(records_), pins=pins,
                  ports=dict(signals=signals, grounds=grounds), bounds=merged['bounds'], geometry=merged,
                  geometry_hash=digest(merged), oa_geometry_sha256=raw_digest(merged),
                  ring_geometry=dict(polygons=ring_polygons, ports=ring_ports),
                  reference=reference_text(options, records_))
    result['points'] = connection_points([dict(i, name=i.get('name')) for i in instances])
    result['assembly_inputs_hash'] = assembly_inputs_hash(assembly)
    result['interface_sections'] = copy.deepcopy(assembly.get('interface_sections'))
    if assembly.get('em_dependency_source'):
        # Scheme b: the EM dependency hash of the interface this assembly comes from (interface_v1.EM_DEP_FIELDS),
        # recorded by nport_metadata and compared by em_status.
        import interface_v1
        result['em_dep_hash'] = interface_v1.em_dependency_hash(assembly['em_dependency_source'], result)
    result['em'] = em_view(result)
    # the only source of ground nets allowed to be one conductor in the EM check: an explicit assembly
    # declaration, validated against the EM geometry (ground nets only, no winding).
    try:
        import magconn
        shared = magconn.validate_shared(copy.deepcopy(options.get('shared_ground_conductors') or []), result['em']['geometry'])
        if shared:
            # Bound to the EM cell: part of the EM geometry (em_hash, written cell) and of the EM contract.
            result['em']['geometry']['metrics']['shared_conductors'] = shared
    except ValueError as exc:
        errors.append(_error('assembly_option', 'shared_ground_conductors: %s' % exc))
        result['ok'] = False
        return result
    result['em_fingerprint'] = result_fingerprint(result)
    return result


def em_view(result):
    """The EM cell of an assembly: Passive_TOP + context rings, its top-level pins (labels) and port protocol.

    fixed: every ground conductor keeps its own label (PGS_GND when tied to the ring, GND_RING, VDD_RING) and
    is a fixed ground pin (0 V with the stack-bottom reference).  local (contract): every port returns to the
    GND ring pin; the PGS (pgs_ground ring) and the VDD ring (an AC ground) carry the same label, which EMX
    joins electrically, so they are tied to that one reference node and present in the port definitions
.
    """
    options = result['options']
    gnd = result.get('ring')
    local = options['reference'] == 'local' and gnd is not None
    label = {}
    for port in result['geometry']['ports']:
        if local and port.get('role') == 'pgs' and options['pgs_ground'] == 'ring':
            label[port['name']] = gnd['pin']
    em_ports = []
    for port in result['geometry']['ports']:
        item = copy.deepcopy(port)
        item['name'] = label.get(port['name'], port['name'])
        if item['name'] != port['name']:
            item.update(kind='ground', winding='GND', endpoint=None)
        em_ports.append(item)
    for port in result['ring_geometry']['ports']:
        item = copy.deepcopy(port)
        if local:
            item['name'] = gnd['pin']
        item.update(kind='ground', winding='GND', endpoint=None)
        em_ports.append(item)
    for item in em_ports:
        if item.get('kind') == 'ground':
            item.update(winding='GND', endpoint=None)
    signals = list(result['ports']['signals'])
    grounds = []
    for item in em_ports:
        if item['kind'] == 'ground' and item['name'] not in grounds:
            grounds.append(item['name'])
    geometry = dict(polygons=result['geometry']['polygons'] + result['ring_geometry']['polygons'],
                    vias=result['geometry']['vias'], ports=em_ports, bounds=_bounds(result['geometry']['polygons'] +
                                                                                     result['ring_geometry']['polygons']),
                    metrics=dict(assembly=True, em_cell=True, expected_windings=[]))
    protocol = 'local_returns' if local else 'fixed_ground_pins'
    return dict(ports=em_ports, signals=signals, grounds=grounds, protocol=protocol,
                return_map={name: gnd['pin'] for name in signals} if local else None,
                label_map=label, geometry=geometry,
                bottom=[p['name'] for p in em_ports if p.get('emx_contact') == 'bottom'])


def reference_text(options, rings):
    if not rings:
        return 'proc stack-bottom reference (no assembly ring)' + (
            '; PGS pins fixed to zero' if options['pgs_ground'] == 'ring' else '')
    if options['reference'] == 'local':
        gnd = next(r for r in rings if r['role'] == 'gnd')
        tied = [name for name, on in (('PGS', options['pgs_ground'] == 'ring'),
                                      ('VDD ring', any(r['role'] == 'vdd_ac_ground' for r in rings))) if on]
        return ('every port returns to the GND ring pin %s (local_returns)' % gnd['pin'] +
                ('; %s carry the same label (tied to it)' % ' and '.join(tied) if tied else ''))
    names = ', '.join('%s ring %s on %s' % (r['role'], r['pin'], '/'.join(r['layers'])) for r in rings)
    return ('%s fixed to zero with the proc stack-bottom reference (fixed_ground_pins); ' % names
            + ('PGS pins fixed to zero with it' if options['pgs_ground'] == 'ring' else 'PGS pins are driven ports'))


LEGACY_EMX_TIERS = ('S0', 'S3', 'S4', 'S4_M9_FINE')
HIGH_PRECISION_EMX_TIERS = ('EMX_HP', 'EMX_HP_B')
HIGH_PRECISION_EMX_OPTIONS = (
    '--double-precision', '--answer-relative-tolerance=0', '--relative-tolerance=1e-6',
    '--simultaneous-frequencies=0', '--max-blocking=3',
)


def emx_overrides(result, base=None):
    """EMX config overrides for an assembly's EM cell: fixed port order, grounds and reference."""
    em = result['em']
    config = dict(base or {})
    extra = config.pop('extra_frequencies_hz', None) or ()
    config['frequencies_hz'] = emx_frequencies(
        extra, config.get('frequencies_hz') or None, config.get('f_max_hz'), config.pop('harmonics', 7),
        exact_limit=config.pop('exact_harmonic_limit', False))
    config['signal_ports'] = list(em['signals'])
    config['ground_ports'] = list(em['grounds'])
    config['ground_protocol'] = em['protocol']
    centered = bool((result.get('constraints') or {}).get('contact_regions'))
    plan = port_numerics_plan(result)
    numerics = config.get('port_numerics')
    if numerics is None:
        numerics = HIGH_PRECISION_EMX_TIERS[0] if centered else ('S3' if plan['mid_leg'] else 'S0')
    tiers = LEGACY_EMX_TIERS + HIGH_PRECISION_EMX_TIERS
    if numerics not in tiers:
        raise ValueError('port_numerics must be one of {}.'.format(', '.join(tiers)))
    high_precision = numerics in HIGH_PRECISION_EMX_TIERS
    if high_precision and not centered:
        raise ValueError('{} requires contact_center_1um pin geometry.'.format(numerics))
    # Double-precision Touchstone: the open-circuit Z of an assembly's floating conductors is ill-conditioned at low
    # frequency, so every printed digit counts.
    key = 'options_text' if 'options_text' in config or 'extra_options' not in config else 'extra_options'
    text = config.get(key) or ''
    present = {word.split('=', 1)[0] for word in shlex.split(text)}
    defaults = list(HIGH_PRECISION_EMX_OPTIONS if high_precision else ()) + ['--print-double']
    # Uniform excitation suppresses the zero-impedance parasitic return within an open mid-leg port region.
    if (em['bottom'] or high_precision) and config.get('uniform_sources') is not False:
        defaults.append('--uniform-sources')
    missing = [flag for flag in defaults if flag.split('=', 1)[0] not in present]
    if missing:
        config[key] = ' '.join([text, *missing]).strip()
    if em['protocol'] == 'local_returns':
        config['return_map'] = dict(em['return_map'])
    if centered:
        if config.get('internal_region_um') is not None:
            raise ValueError('contact_center_1um uses geometric pin boxes; internal_region_um must be null.')
        config['internal_region_um'] = None
    if high_precision:
        fine = numerics == 'EMX_HP_B'
        config.setdefault('edge_um', 0.5 if fine else 1.0)
        config.setdefault('edge_width', {} if fine else {'m9': 0.5})
        config.setdefault('mode_pairs', [])
    elif numerics != 'S0':
        if not centered:
            config.setdefault('internal_region_um', 1.0 if numerics == 'S3' else 0.5)
        config.setdefault('mode_pairs', plan['pairs'])
        edge = {layer: 0.5 for layer in plan['layers']}
        if numerics == 'S4_M9_FINE':
            edge['m9'] = 0.25
        config.setdefault('edge_width', edge)
    if config.get('mode_pairs') == 'auto':
        config['mode_pairs'] = plan['pairs']
    config['port_numerics'] = numerics
    return config


def winding_ports(result):
    """Driven terminals grouped by magnet and Flux winding role from the interface's leg IDs."""
    from flux_api import PIN_ROLES

    signals = set(result['em']['signals'])
    groups, seen = {}, set()
    for pin in result['pins']:
        if pin['name'] not in signals or pin['name'] in seen:
            continue
        seen.add(pin['name'])
        leg = pin.get('leg') or pin.get('source_name')
        role = PIN_ROLES.get(leg)
        if not role or not role['winding']:
            continue
        key = (pin['instance'], role['winding_role'])
        groups.setdefault(key, {}).setdefault(role['terminal'], []).append(pin)
    return groups


def _pin_distance(pin):
    distance = pin.get('from_root_um')
    return distance if distance is not None else 0.0, pin['name']


def winding_pairs(result):
    """Use the farthest declared positive/negative landing of each complete winding."""
    checks = []
    for (magnet, winding), terminals in sorted(winding_ports(result).items()):
        ends = [terminals.get(role) for role in ('positive', 'negative')]
        if all(ends):
            pair = [max(rows, key=_pin_distance)['name'] for rows in ends]
            checks.append(dict(magnet=magnet, winding=winding, pair=pair,
                               ground=[p['name'] for p in terminals.get('center_tap', [])]))
    return checks


def port_numerics_plan(result):
    """Match disjoint P/N modes for every winding at corresponding stations (10 nm tolerance)."""
    bottoms = result['em'].get('bottom')
    legs = {(r['name'], leg['leg']): leg for r in result['instances'] for leg in r['legs']}
    pairs, layers = [], set()
    multi_pin_leg = False
    for terminals in winding_ports(result).values():
        positive = [p for p in terminals.get('positive', []) if p.get('from_root_um') is not None]
        negative = [p for p in terminals.get('negative', []) if p.get('from_root_um') is not None]
        multi_pin_leg |= max(len(positive), len(negative)) > 1
        for pin in positive + negative:
            layer = pin.get('layer') or legs.get((pin['instance'], pin.get('leg')), {}).get('layer')
            if layer:
                layers.add(layer.lower())

        def matches(first, second):
            a, b = (int(round(p['from_root_um'] * 1000)) for p in (first, second))
            if abs(a - b) <= 10:
                return True
            # Asymmetric crossover routes can have different coil-side roots.
            al = legs.get((first['instance'], first.get('leg')), {}).get('length_um')
            bl = legs.get((second['instance'], second.get('leg')), {}).get('length_um')
            return al is not None and bl is not None and abs((round(al * 1000) - a) - (round(bl * 1000) - b)) <= 10

        for p in positive:
            candidates = [n for n in negative if matches(p, n)]
            if len(candidates) == 1 and sum(matches(q, candidates[0]) for q in positive) == 1:
                pairs.append([p['name'], candidates[0]['name']])
    # Fixed order matters for solver reproducibility.
    return dict(mid_leg=bool(bottoms) if bottoms is not None else multi_pin_leg, pairs=sorted(pairs), layers=sorted(layers))


def companion_pins(result):
    """Keep taps and winding endpoints, including the primary/secondary Q pairs."""
    keep = set(result['em']['signals'])
    for terminals in winding_ports(result).values():
        for terminal in ('positive', 'negative'):
            rows = sorted(terminals.get(terminal, []), key=_pin_distance)
            if len(rows) > 2:
                discard = rows[:-1] if terminals.get('center_tap') else rows[1:-1]
                keep.difference_update(p['name'] for p in discard)
    return [name for name in result['em']['signals'] if name in keep]


def run_companion(job, result, source_context, run_dir=None, batch_size=None, before_solve=None):
    """Solve the companion few-port nport of a completed assembly job (same EM cell, GDS and settings, terminal and
    CT pins only, no differential modes) and return (companion job, its nport metadata).  Written to
    ``run_dir`` (default: <job run_dir>/../companion)."""
    import emx_adapter
    check_job_outputs(job)
    keep = companion_pins(dict(result, em=verified_em(result)))
    run_dir = Path(run_dir) if run_dir else Path(job['run_dir']).parent / 'companion'
    companion = emx_adapter.prepare_companion(job, keep, run_dir)
    if batch_size is None:
        emx_adapter.run_companion(companion, source_context['runtime'])
    else:
        emx_adapter.run_frequency_segments(companion, source_context['runtime'], batch_size, before_solve)
    return companion, nport_metadata(companion, result)


def register_companion(meta, companion_meta, directory):
    """Record the companion nport in the main nport metadata (nport_checks uses it as the |dQ| reference)."""
    meta = dict(meta)
    meta['companion'] = dict(directory=str(directory), touchstone=companion_meta['touchstone'],
                             touchstone_sha256=companion_meta['touchstone_sha256'],
                             ports=[p['name'] for p in companion_meta['ports']],
                             fingerprint=companion_meta.get('fingerprint'))
    return meta



def exact_frequency_delivery(meta):
    """Publish a solver model on the uniquely matched requested grid, retaining the raw SNP."""
    import emx_adapter

    source = Path(meta['touchstone'])
    source_hash = meta['touchstone_sha256']
    if emx_adapter._hash_job(str(source)) != source_hash:
        raise ValueError('Raw EMX Touchstone SHA-256 differs before exact-grid delivery.')
    count = meta['port_count']
    net = emx_adapter.read_touchstone(str(source), count, meta['frequencies_hz'])
    if all(row['frequency_hz'] == row['reported_frequency_hz'] for row in net['rows']):
        return meta
    target = source.with_name(source.stem + '.exact-grid' + source.suffix)
    emx_adapter.write_touchstone(target, net, 'Verified requested frequencies from EMX. Raw Touchstone SHA-256: %s' % source_hash)
    return dict(meta, touchstone=str(target), touchstone_sha256=emx_adapter._hash_job(str(target)),
                raw_touchstone=dict(path=str(source), sha256=source_hash))

def _write_json(path, value):
    import jobfiles
    jobfiles.replace(path.parent, path.name, json.dumps(value, indent=2, allow_nan=False) + '\n')


def quick_frequencies(band_hz, f0_hz, requested):
    """The experiment grid spans the complete operating band, with five to seven samples."""
    lo, hi = (round(f, 3) for f in band_hz)
    if requested is None:
        grid = [lo + (hi - lo) * i / 6 for i in range(7)]
        if lo < f0_hz < hi:
            index = min(range(1, 6), key=lambda i: abs(grid[i] - f0_hz))
            grid[index] = f0_hz
    else:
        if not isinstance(requested, (list, tuple)) or not all(
                isinstance(f, (int, float)) and not isinstance(f, bool) and math.isfinite(f) for f in requested):
            raise ValueError('Quick EMX frequencies_hz needs a numeric frequency list.')
        grid = requested
    grid = sorted({round(f, 3) for f in grid})
    if not 5 <= len(grid) <= 7 or grid[0] != lo or grid[-1] != hi:
        raise ValueError('Quick EMX needs five to seven distinct frequencies spanning the operating band exactly.')
    return grid


def solve_resources(job):
    """Use the native EMX stage's wall time and sampled process-group peak RSS."""
    segments = job.get('frequency_segments')
    if segments:
        return dict(seconds=sum(row['seconds'] for row in segments),
                    peak_sampled_rss_bytes=max(row['peak_sampled_rss_bytes'] for row in segments))
    stage = next((row for row in job.get('stages', []) if row['stage'] == 'emx'), {})
    return dict(seconds=stage.get('seconds'),
                peak_sampled_rss_bytes=(stage.get('resources') or {}).get('max_sampled_rss_sum_bytes'))


def solve_emx(passive, em_cell, result, source_context, run_dir, band_hz, f0_hz, overrides=None,
              spectre=True, measure_inductance=None, harmonics=7, keepout_reclassification_required=False,
              quick=False, before_solve=None):
    """Verify each tier and optionally measure L from each completed main/companion pair."""
    import emx_adapter
    import nport_checks

    em = verified_em(result)
    result = dict(result, em=em)
    checks = winding_pairs(result)
    if not checks:
        raise ValueError('Automatic EMX needs at least one complete winding with both endpoints declared.')
    lo, hi = band_hz
    if not all(math.isfinite(v) for v in (lo, f0_hz, hi)) or not 0 < lo <= f0_hz <= hi or lo == hi:
        raise ValueError('Require 0 < f_min_hz <= f0_hz <= f_max_hz and a nonzero operating band.')
    # Use the qualified global mesh for automatic tiers. The tier controls
    # its local winding-layer refinement independently.
    base = dict(thickness_um=1.0, via_merge_um=1.0)
    base.update(overrides or {})
    batch_size = base.pop('frequency_batch_size', None)
    if batch_size is not None and (type(batch_size) is not int or not 2 <= batch_size <= 256):
        raise ValueError('frequency_batch_size must be an integer from 2 to 256.')
    requested_tier = base.pop('port_numerics', None)
    managed = {'f_max_hz', 'harmonics'} & set(base)
    if managed:
        raise ValueError('The EM band controls settings: %s.' % ', '.join(sorted(managed)))
    extras = list(base.pop('extra_frequencies_hz', None) or ())
    exact_limit = base.pop('exact_harmonic_limit', False)
    if not isinstance(exact_limit, bool) or (exact_limit and quick):
        raise ValueError('exact_harmonic_limit is a boolean setting for full-band EMX only.')
    limit_hz = None if quick else harmonic_limit_hz(hi, harmonics, exact=exact_limit)
    if quick:
        if extras:
            raise ValueError('Quick EMX accepts frequencies_hz as a single working-band grid.')
        base['frequencies_hz'] = quick_frequencies(band_hz, f0_hz, base.get('frequencies_hz'))
    else:
        base.update(f_max_hz=hi, harmonics=harmonics, extra_frequencies_hz=extras + [lo, f0_hz, hi])
        if exact_limit:
            base['exact_harmonic_limit'] = True
    directory = Path(run_dir).resolve()
    directory.mkdir(parents=True)
    receipt_path = directory / 'emx_selection.json'
    receipt = dict(selected=None, status='running', band_hz=list(band_hz), f0_hz=f0_hz,
                   harmonics=harmonics, automatic_max_hz=limit_hz, attempts=[],
                   keepout_reclassification_required=keepout_reclassification_required)
    if quick:
        receipt.update(quick=True, frequencies_hz=base['frequencies_hz'])
    _write_json(receipt_path, receipt)
    centered = bool((result.get('constraints') or {}).get('contact_regions'))
    if requested_tier is not None:
        tiers = (requested_tier,)
    elif centered:
        tiers = HIGH_PRECISION_EMX_TIERS[:1] if quick else HIGH_PRECISION_EMX_TIERS
    elif quick:
        tiers = ('S0',)
    else:
        tiers = LEGACY_EMX_TIERS[1:] if em['bottom'] else LEGACY_EMX_TIERS[:1]
    for tier in tiers:
        if tier not in LEGACY_EMX_TIERS + HIGH_PRECISION_EMX_TIERS:
            raise ValueError('Unknown port_numerics tier: {!r}.'.format(tier))
        attempt_dir = directory / tier
        attempt_dir.mkdir()
        checks_dir = attempt_dir / 'checks'
        attempt = dict(tier=tier, status='running', directory=str(attempt_dir))
        receipt['attempts'].append(attempt)
        _write_json(receipt_path, receipt)
        job, companion_job = {}, {}
        try:
            settings = dict(base, port_numerics=tier)
            if tier in LEGACY_EMX_TIERS:
                settings.setdefault('edge_um', 1.0)
            job = prepare_emx(passive, em_cell, result, source_context, settings,
                              attempt_dir / 'main', pairs=[row['pair'] for row in checks], companion='auto')
            if job.get('process'):
                receipt['process'] = copy.deepcopy(job['process'])
            runtime = source_context['runtime']
            if batch_size is None:
                if before_solve is not None:
                    emx_adapter.export_layout(job, runtime)
                    before_solve()
                emx_adapter.run_job(job, runtime)
            else:
                emx_adapter.run_frequency_segments(job, runtime, batch_size, before_solve)
            companion_dir = attempt_dir / 'companion'
            if batch_size is None:
                if before_solve is not None:
                    before_solve()
                companion_job, companion = run_companion(job, result, source_context, companion_dir)
            else:
                companion_job, companion = run_companion(job, result, source_context, companion_dir,
                                                         batch_size=batch_size, before_solve=before_solve)
            meta = nport_metadata(job, result)
            if exact_limit:
                meta = exact_frequency_delivery(meta)
                companion = exact_frequency_delivery(companion)
            _write_json(companion_dir / 'nport.json', companion)
            meta = register_companion(meta, companion, companion_dir)
            _write_json(attempt_dir / 'nport.json', meta)
            band = [f / G for f in job['frequencies_hz'] if round(lo, 3) <= f <= round(hi, 3)]
            report = nport_checks.run_pairs(attempt_dir, band, spectre=False, out=checks_dir, exact_frequencies=quick)
            if quick:
                companion_report = nport_checks.run_pairs(companion_dir, band, spectre=False,
                                                          out=companion_dir / 'checks', exact_frequencies=True)
                if companion_report['errors'] or companion_report['passivity']['violations']:
                    report['trust'] = 'untrusted'
            for label, solved_job in [('main', job), ('companion', companion_job)]:
                if solved_job.get('effective_settings'):
                    attempt[label] = dict(settings=solved_job['effective_settings'],
                                          resources=solve_resources(solved_job),
                                          job=str(Path(solved_job['run_dir']) / 'job.json'))
            attempt.update(status=report['trust'], pairs=[
                dict(pair=row['pair'], monotonic=row['r_monotonic']['monotonic'],
                     max_abs_dQ=(row['companion'] or {}).get('max_abs_dQ')) for row in report['pairs']])
            if measure_inductance is not None and not quick:
                attempt['inductance_checks'] = measure_inductance(meta)
        except Exception as exc:
            if quick and job:
                attempt['main'] = dict(settings=job.get('effective_settings'), resources=solve_resources(job),
                                       job=str(attempt_dir / 'main' / 'job.json'))
                companion_receipt = attempt_dir / 'companion' / 'job.json'
                if companion_receipt.is_file():
                    companion_job = json.loads(jobfiles.read_text_file(companion_receipt))
                    attempt['companion'] = dict(settings=companion_job.get('effective_settings'),
                                                resources=solve_resources(companion_job), job=str(companion_receipt))
            attempt.update(status='error', error=str(exc))
            receipt['status'] = 'error'
            _write_json(receipt_path, receipt)
            raise
        if quick:
            receipt.update(status='completed', trust=report['trust'], diagnostic_tier=tier,
                           nport_checks=str(checks_dir / 'nport_checks.json'),
                           companion_checks=str(companion_dir / 'checks' / 'nport_checks.json'))
            _write_json(receipt_path, receipt)
            return None, receipt
        if report['trusted'] and not report['errors']:
            receipt.update(selected=tier, status='trusted')
            meta['numerics_selection'] = copy.deepcopy({k: v for k, v in receipt.items() if k != 'process'})
            _write_json(attempt_dir / 'nport.json', meta)
            _write_json(directory / 'nport.json', meta)
            _write_json(receipt_path, receipt)
            if spectre:
                nport_checks.run_pairs(attempt_dir, band, spectre=True, out=directory / 'checks')
            return meta, receipt
        _write_json(receipt_path, receipt)
    receipt['status'] = 'untrusted'
    _write_json(receipt_path, receipt)
    return None, receipt


def write_oa(result, library, source_context, cell=None, annotate=True):
    """Write the merged cell into OA (staging cell + ccpRename) and verify the readback; with ``annotate`` (default)
    every pin also gets its pin-purpose rectangle and label (annotate_pins), so any export carries them."""
    import backend
    from cadence import write_cell
    from runtime_config import permitted_library
    if not result.get('ok'):
        raise ValueError('Only a valid assembly can be written.')
    cell = cell or result.get('cell')
    if not isinstance(cell, str) or not NAME.fullmatch(cell):
        raise ValueError('The Passive_TOP cell name is missing or invalid.')
    entry = backend._frozen_entry(source_context, library)
    tech = entry['_tech']
    library_path = permitted_library(tech['library_path'], entry['workspace'], tech, context=tech.get('_permission_context'),
                                     runtime=source_context['runtime'])
    if (library_path / cell).exists():
        raise ValueError('The Passive_TOP cell already exists; existing cells are never overwritten.')
    design = dict(schema=SCHEMA, cell=cell, options=result['options'], ring=result.get('ring'), rings=result.get('rings'),
                  assembly_hash=result['geometry_hash'],
                  instances=[dict(name=r['name'], origin=r['origin'], orientation=r['orientation'], geometry_hash=r['geometry_hash'],
                                  design=r['design']) for r in result['instances']])
    with backend.GENERATE_LOCK:
        written = write_cell(library, cell, entry['workspace'], tech, dict(ok=True, geometry=result['geometry'], warnings=[]),
                             design, runtime=source_context['runtime'])
    if written.get('geometry_hash') != result['oa_geometry_sha256']:
        raise RuntimeError('The written geometry hash differs from the assembly.')
    if annotate:
        written['annotation'] = annotate_pins(written, result, source_context)
    return written


def write_em_cell(result, library, source_context, passive, cell=None):
    """Write the EM cell: an instance of the written Passive_TOP + the context rings + the EM labels as pins.

    Passive_TOP itself never contains the rings.  Staging cell + ccpRename as for
    Passive_TOP; the readback checks the instance, the ring shapes and every pin.
    """
    import backend
    import evidence
    import cadence
    from cadence import job_dir, run_skill, skill
    from runtime_config import permitted_library
    if not result.get('ok'):
        raise ValueError('Only a valid assembly can be written.')
    if passive.get('geometry_hash') != result['oa_geometry_sha256']:
        raise ValueError('The written Passive_TOP is not this assembly (geometry hash differs).')
    cell = cell or passive['cell'] + '_EM'
    if not NAME.fullmatch(cell):
        raise ValueError('Invalid EM cell name.')
    entry = backend._frozen_entry(source_context, library)
    tech = entry['_tech']
    runtime = source_context['runtime']
    library_path = permitted_library(tech['library_path'], entry['workspace'], tech, context=tech.get('_permission_context'),
                                     runtime=source_context['runtime'])
    if (library_path / cell).exists():
        raise ValueError('The EM cell already exists; existing cells are never overwritten.')
    em = result['em']
    ring_polygons = result['ring_geometry']['polygons']
    em_hash = raw_digest(em['geometry'])
    stage = '%s__ptop_%s' % (cell[:56], hashlib.sha256((cell + em_hash).encode()).hexdigest()[:12])
    L, C, T, P = skill(library), skill(cell), skill(stage), skill(passive['cell'])
    directory = job_dir('generate', runtime=runtime)
    import jobfiles
    jobfiles.write_new(directory, 'em_geometry.json', json.dumps(em['geometry'], indent=1), 0o644)
    lines = [
        'ptopStaged=nil ptopCommitted=nil',
        'procedure(ptopCleanup() let((obj)',
        ' foreach(c dbGetOpenCellViews() when(c~>libName==%s && c~>cellName==%s dbPurge(c)))' % (L, T),
        ' when(ptopStaged && !ptopCommitted obj=ddGetObj(%s %s) when(obj ddDeleteObj(obj)))' % (L, T),
        '))',
        'procedure(ptopWrite() let((lib tf master cv inst s n term pin out)',
        'lib=ddGetObj(%s)' % L,
        'unless(lib && lib~>readPath==%s error("PTOP library binding changed"))' % skill(cadence.expected_library_string(library_path, tech, runtime)),
        'tf=techGetTechFile(lib)',
        'unless(tf && tf~>libName==%s error("PTOP attached technology changed"))' % skill(tech['technology']),
        'when(ddGetObj(%s %s) error("PTOP EM cell already exists"))' % (L, C),
        'when(ddGetObj(%s %s) error("PTOP staging cell already exists"))' % (L, T),
        'master=dbOpenCellViewByType(%s %s "layout" "" "r")' % (L, P),
        'unless(master error("PTOP Passive_TOP layout missing"))',
        'unless(dbGetPropByName(master "tfgenGeometryHash") && dbGetPropByName(master "tfgenGeometryHash")~>value==%s '
        'error("PTOP Passive_TOP changed since it was written"))' % skill(passive['geometry_hash']),
        'ptopStaged=t',
        'cv=dbOpenCellViewByType(%s %s "layout" "maskLayout" "w")' % (L, T),
        'unless(cv error("PTOP cannot create the EM cell"))',
        'inst=dbCreateInst(cv master "Passive_TOP" list(0 0) "R0")',
        'unless(inst error("PTOP instance creation failed"))',
    ]
    for net in sorted({poly['net'] for poly in ring_polygons}):
        lines.append('dbMakeNet(cv %s)' % skill(net))
    for poly in ring_polygons:
        lines += ['s=dbCreatePolygon(cv list(%s "drawing") %s)' % (skill(poly['layer']), skill(poly['points'])),
                  'unless(s error("PTOP ring polygon failed"))',
                  's~>net=dbFindNetByName(cv %s)' % skill(poly['net'])]
    named = set()
    for port in em['ports']:
        pin_name = None if port['name'] in named else port['name']
        named.add(port['name'])
        lines += ['n=dbMakeNet(cv %s)' % skill(port['name']),
                  'term=or(dbFindTermByName(cv %s) dbCreateTerm(n %s "inputOutput"))' % (skill(port['name']), skill(port['name'])),
                  's=dbCreateRect(cv list(%s "drawing") %s)' % (skill(port['layer']), skill(port['bbox'])),
                  's~>net=n',
                  'pin=dbCreatePin(n s %s term)' % ('nil' if pin_name is None else skill(pin_name)),
                  'unless(pin error("PTOP pin binding failed"))',
                  ('pin~>accessDir=list("top" "bottom" "left" "right")' if port.get('access_direction') == 'internal'
                   else 'pin~>accessDir=list(%s)' % skill(port.get('access_direction', 'bottom')))]
    lines += [
        'dbReplaceProp(cv "ptopEmHash" "string" %s)' % skill(em_hash),
        'dbReplaceProp(cv "ptopPassiveCell" "string" %s)' % P,
        'dbReplaceProp(cv "ptopPassiveHash" "string" %s)' % skill(passive['geometry_hash']),
        'unless(dbSave(cv) error("PTOP save failed"))',
        'dbClose(cv)',
        'unless(car(errset(ccpRename(gdmCreateSpec(%s %s nil nil "CDBA") gdmCreateSpec(%s %s nil nil "CDBA") nil) t)) '
        'error("PTOP EM cell appeared meanwhile; nothing was overwritten"))' % (L, T, L, C),
        'ptopCommitted=t',
        'cv=dbOpenCellViewByType(%s %s "layout" "" "r")' % (L, C),
        'unless(cv && dbGetPropByName(cv "ptopEmHash")~>value==%s error("PTOP EM cell readback failed"))' % skill(em_hash),
        'out=outfile(%s)' % skill(str(directory / 'em_readback.tsv')),
        'foreach(i cv~>instances fprintf(out "INST\\t%s\\t%s\\t%s\\t%L\\t%s\\n" i~>name i~>libName i~>cellName i~>xy i~>orient))',
        'foreach(s cv~>shapes when(s~>objType=="polygon" fprintf(out "POLYGON\\t%L\\t%L\\t%L\\t%L\\t%L\\n" s~>objType s~>lpp s~>points s~>bBox s~>net~>name)))',
        'foreach(term cv~>terminals fprintf(out "PORT\\t%s\\t%L\\t%L\\t%L\\n" term~>name term~>net~>name term~>pins~>fig~>bBox term~>pins~>fig~>lpp))',
        'foreach(term cv~>terminals foreach(pin term~>pins fprintf(out "PINACCESS\\t%s\\t%L\\t%L\\t%L\\t%L\\n" term~>name pin~>accessDir term~>direction pin~>fig~>bBox pin~>fig~>lpp)))',
        'close(out)', 'dbClose(cv)', 'printf("TFGEN_SUCCESS\\n")', 't))',
        'if(errset(ptopWrite() t) then exit(0) else progn(errset(ptopCleanup() t) exit(1)))',
    ]
    with backend.GENERATE_LOCK:
        output = run_skill('\n'.join(lines) + '\n', entry['workspace'], directory, cds_lib=tech.get('cds_lib'), runtime=runtime)
    if 'TFGEN_SUCCESS' not in output:
        raise RuntimeError('Cadence did not return the success marker for the EM cell.')
    rows = [line.split('\t') for line in jobfiles.read_text(directory, 'em_readback.tsv').splitlines()]
    instances = [r for r in rows if r[0] == 'INST']
    origin = evidence.sexpr(instances[0][4]) if len(instances) == 1 else None
    if (len(instances) != 1 or instances[0][2] != library or instances[0][3] != passive['cell'] or instances[0][5] != 'R0'
            or not evidence.close_numbers(origin, [0, 0])):
        raise RuntimeError('EM cell readback: the Passive_TOP instance differs.')
    polygons = [r for r in rows if r[0] == 'POLYGON']
    canon = lambda pts: sorted(tuple(round(float(c), 6) for c in p) for p in pts)
    want = sorted((p['layer'], p['net'], tuple(canon(p['points']))) for p in ring_polygons)
    got = sorted((evidence.sexpr(r[2])[0], evidence.sexpr(r[5]), tuple(canon(evidence.sexpr(r[3])))) for r in polygons)
    if want != got:
        raise RuntimeError('EM cell readback: ring shapes differ.')
    terms = {}
    for port in em['ports']:
        terms.setdefault(port['name'], []).append(port)
    access = [r for r in rows if r[0] == 'PINACCESS']
    if sorted({r[1] for r in access}) != sorted(terms) or len(access) != len(em['ports']):
        raise RuntimeError('EM cell readback: pins differ.')
    for port in em['ports']:
        direction = 'internal' if port.get('access_direction') == 'internal' else port.get('access_direction', 'bottom')
        found = [r for r in access if r[1] == port['name'] and evidence.close_numbers(evidence.sexpr(r[4]), port['bbox'], 1e-6) and
                 evidence.sexpr(r[5])[0] == port['layer'] and
                 ((sorted(evidence.sexpr(r[2])) == ['bottom', 'left', 'right', 'top']) if direction == 'internal'
                  else evidence.sexpr(r[2]) == [direction])]
        if not found:
            raise RuntimeError('EM cell readback: pin %s differs.' % port['name'])
    return dict(ok=True, library=library, cell=cell, view='layout', passive_cell=passive['cell'],
                passive_hash=passive['geometry_hash'], em_hash=em_hash, run_dir=str(directory),
                report=str(directory / 'em_readback.tsv'), pins=len(em['ports']), ring_shapes=len(ring_polygons))


def annotate_pins(passive, result, source_context):
    """Passive_TOP pins as the PDK expects them in GDS -- a rectangle on (layer "pin") and a label with the pin
    name on (layer "pin") for every pin figure, next to the drawing-purpose pin shapes.  Written into the existing
    Passive_TOP (its geometry hash property is unchanged: the electrical geometry is the same); readback checked."""
    import backend
    from cadence import job_dir, run_skill, skill
    if passive.get('geometry_hash') != result['oa_geometry_sha256']:
        raise ValueError('The written Passive_TOP is not this assembly.')
    entry = backend._frozen_entry(source_context, passive['library'])
    tech = entry['_tech']
    L, C = skill(passive['library']), skill(passive['cell'])
    directory = job_dir('generate', runtime=source_context['runtime'])
    ports = result['geometry']['ports']
    lines = ['procedure(ptopAnnotate() let((cv s lbl out n)',
             'cv=dbOpenCellViewByType(%s %s "layout" "" "a")' % (L, C),
             'unless(cv error("PTOP cannot open Passive_TOP"))',
             'unless(dbGetPropByName(cv "tfgenGeometryHash")~>value==%s error("PTOP Passive_TOP changed"))' % skill(passive['geometry_hash']),
             'when(dbGetPropByName(cv "ptopPinAnnotation") error("PTOP pins already annotated"))']
    for port in ports:
        (x0, y0), (x1, y1) = port['bbox']
        centre = [round((x0 + x1) / 2, 6), round((y0 + y1) / 2, 6)]
        lines += ['s=dbCreateRect(cv list(%s "pin") %s)' % (skill(port['layer']), skill(port['bbox'])),
                  'unless(s error("PTOP pin-purpose rectangle failed"))',
                  'n=dbFindNetByName(cv %s) when(n s~>net=n)' % skill(port['net']),
                  'lbl=dbCreateLabel(cv list(%s "pin") %s %s "centerCenter" "R0" "stick" 0.5)'
                  % (skill(port['layer']), skill(centre), skill(port['name'])),
                  'unless(lbl error("PTOP pin label failed"))']
    lines += ['dbReplaceProp(cv "ptopPinAnnotation" "string" "pin purpose rectangles and labels")',
              'unless(dbSave(cv) error("PTOP save failed"))', 'dbClose(cv)',
              'cv=dbOpenCellViewByType(%s %s "layout" "" "r")' % (L, C),
              'out=outfile(%s)' % skill(str(directory / 'pin_annotation.tsv')),
              'foreach(s cv~>shapes when(s~>purpose=="pin" && s~>objType=="rect" fprintf(out "RECT\\t%L\\t%L\\n" s~>layerName s~>bBox)))',
              'foreach(s cv~>shapes when(s~>objType=="label" fprintf(out "LABEL\\t%L\\t%L\\t%L\\t%L\\n" s~>layerName s~>purpose s~>theLabel s~>xy)))',
              'close(out)', 'dbClose(cv)', 'printf("TFGEN_SUCCESS\\n")', 't))',
              'if(errset(ptopAnnotate() t) then exit(0) else exit(1))']
    with backend.GENERATE_LOCK:
        output = run_skill('\n'.join(lines) + '\n', entry['workspace'], directory, cds_lib=tech.get('cds_lib'),
                           runtime=source_context['runtime'])
    if 'TFGEN_SUCCESS' not in output:
        raise RuntimeError('Cadence did not return the success marker for the pin annotation.')
    rows = [line.split('\t') for line in jobfiles.read_text(directory, 'pin_annotation.tsv').splitlines()]
    rects = [r for r in rows if r[0] == 'RECT']
    labels = [r for r in rows if r[0] == 'LABEL']
    names = sorted(r[3].strip('"') for r in labels)
    if len(rects) != len(ports) or names != sorted(p['name'] for p in ports):
        raise RuntimeError('Pin annotation readback differs (%d rectangles, labels %s).' % (len(rects), names))
    return dict(rectangles=len(rects), labels=names, run_dir=str(directory))


def export_gds(library, cell, geometry, source_context, run_dir, passive=None, overrides=None):
    """Stream a written cell (Passive_TOP, EM cell) to GDS with the native pin properties; returns the GDS path and its
    audit (pins and real-metal connectivity checked against ``geometry``).  With ``passive`` (write_oa's record)
    the geometry must be the one written to that cell (nothing the check relies on is taken on trust).  ``overrides``:
    the EMX options of the run; its explicit process file, layer map and tools are used here too."""
    if passive is not None and (passive.get('cell') != cell or raw_digest(geometry) != passive.get('geometry_hash')):
        raise ValueError('export_gds: the geometry is not the one written to %s (write_oa record).' % cell)
    import backend
    import emx_adapter
    entry = backend._frozen_entry(source_context, library)
    tech = entry['_tech']
    source = dict(library=library, cell=cell, view='layout', technology=entry['technology'], workspace=entry['workspace'],
                  cds_lib=entry['cds_lib'], library_path=tech['library_path'])
    config = emx_adapter.discover_config(entry['technology'], source_context['runtime'],     # the one discovery (explicit choice >
                                         emx_adapter.tool_choice(overrides))         # TFGEN_EMX_* > workspace > installation)
    import magconn
    config['conductor_stack'] = magconn.conductor_stack(tech)
    config.pop('shared_conductors', None)
    job = emx_adapter.prepare_job(source, geometry, config, run_dir)
    emx_adapter.export_layout(job, source_context['runtime'])
    audit = job['gds_audit']
    if passive is None:
        # Public entry: optional, but the report says the geometry was taken as given.
        note = 'geometry identity not verified (export_gds called without the write_oa record)'
        audit.setdefault('warnings', []).append(note)
        if isinstance(audit.get('connectivity'), dict):
            audit['connectivity'].setdefault('warnings', []).append(note)
    audit['geometry_identity'] = 'verified against the write_oa record' if passive is not None else 'not verified'
    return job['outputs']['gds'], audit


def verified_em(result):
    """The EM view rebuilt from the assembly (geometry, pins, rings, options) -- port order, driven / ground sets,
    protocol, returns, bottom contacts -- with the shared-ground declaration validated against the rebuilt driven
    set.  Any difference from ``result['em']`` is refused."""
    import magconn
    fresh = em_view(copy.deepcopy(result))
    shared = magconn.validate_shared(copy.deepcopy((result.get('options') or {}).get('shared_ground_conductors')),
                                     fresh['geometry'])
    if shared:
        fresh['geometry']['metrics']['shared_conductors'] = shared
    given = result.get('em') or {}
    for key in ('signals', 'grounds', 'protocol', 'return_map', 'bottom', 'ports'):
        if digest(fresh.get(key)) != digest(given.get(key)):
            raise ValueError('The assembly result\'s EM %s is not the one the assembly defines.' % key)
    if raw_digest(fresh['geometry']) != raw_digest(given.get('geometry')):
        raise ValueError('The assembly result\'s EM geometry is not the one the assembly defines.')
    return fresh


def prepare_emx(passive, em_cell, result, source_context, overrides=None, run_dir=None, pairs=None, companion=None):
    """EMX job of the written EM cell (Passive_TOP + rings); ``pairs`` adds L/Q between pins.  ``companion='auto'``
    records the request for a companion few-port solve (terminal + CT pins, :func:`run_companion` after the main
    solve, products under <run_dir>/../companion, registered with :func:`register_companion`)."""
    if companion not in (None, 'auto'):
        raise ValueError("companion must be None or 'auto'.")
    import backend
    import emx_adapter
    import emx_search
    if passive.get('geometry_hash') != result['oa_geometry_sha256']:
        raise ValueError('The written Passive_TOP is not this assembly (geometry hash differs); write it again.')
    if em_cell.get('passive_cell') != passive.get('cell') or em_cell.get('em_hash') != raw_digest(result['em']['geometry']):
        raise ValueError('The EM cell does not belong to this Passive_TOP / assembly.')
    result = dict(result, em=verified_em(result))     # never the result's em fields as given
    if em_cell.get('em_hash') != raw_digest(result['em']['geometry']):
        raise ValueError('The EM cell does not belong to this Passive_TOP / assembly.')
    entry = backend._frozen_entry(source_context, passive['library'])
    tech = entry['_tech']
    source = dict(library=passive['library'], cell=em_cell['cell'], view='layout', technology=entry['technology'],
                  workspace=entry['workspace'], cds_lib=entry['cds_lib'], library_path=tech['library_path'])
    config = emx_adapter.discover_config(entry['technology'], source_context['runtime'], emx_overrides(result, overrides))
    import magconn
    config['conductor_stack'] = magconn.conductor_stack(tech)
    config.pop('shared_conductors', None)           # never from the caller; prepare_job reads the EM geometry
    job = emx_adapter.prepare_job(source, result['em']['geometry'], config, run_dir)
    if companion == 'auto':
        job['companion_request'] = dict(mode='auto', pins=companion_pins(result))
    if job['ports']['signals'] != result['em']['signals']:
        raise RuntimeError('EMX port order differs from the assembly pin order.')
    specs = []
    for pair in pairs or []:
        for metric in ('L', 'Q'):
            spec = dict(metric=metric, pins=list(pair))
            specs.append(dict(key=emx_search.metric_key(spec), metric=metric, pins=list(pair)))
    job['metric_specs'] = specs
    job['assembly'] = dict(passive_cell=passive['cell'], passive_oa_hash=passive['geometry_hash'], em_cell=em_cell['cell'],
                           em_hash=em_cell['em_hash'], passive_geometry_file=str(Path(passive['run_dir']) / 'geometry.json'),
                           em_geometry_file=str(Path(em_cell['run_dir']) / 'em_geometry.json'))
    return job


def _from_root(pin, records):
    """Distance along the leg from its root to the pin centre (also for end and ratio pins)."""
    if pin.get('from_root_um') is not None:
        return pin['from_root_um']
    record = next((r for r in records if r['name'] == pin.get('instance')), None)
    leg_id = pin.get('leg') or pin.get('source_name')
    leg = next((l for l in (record or {}).get('legs', []) if l['leg'] == leg_id), None)
    if leg is None:
        return None
    (x0, y0), (x1, y1) = pin['bbox']
    centre = [(x0 + x1) / 2, (y0 + y1) / 2]
    best, walked = None, 0.0
    line = leg['centerline']
    for a, b in zip(line, line[1:]):
        span = math.hypot(b[0] - a[0], b[1] - a[1])
        if span <= 1e-12:
            continue
        t = max(0.0, min(span, ((centre[0] - a[0]) * (b[0] - a[0]) + (centre[1] - a[1]) * (b[1] - a[1])) / span))
        x, y = a[0] + (b[0] - a[0]) * t / span, a[1] + (b[1] - a[1]) * t / span
        d = math.hypot(centre[0] - x, centre[1] - y)
        if best is None or d < best[0] - 1e-12:
            best = (d, walked + t)
        walked += span
    return round(best[1], 6) if best else None


def gds_canonical_sha256(path):
    """sha256 of a GDS stream without its time stamps (BGNLIB / BGNSTR dates): the geometry actually solved."""
    import struct
    data = jobfiles.read_file(path)
    out = hashlib.sha256()
    offset = 0
    while offset + 4 <= len(data):
        size, kind, datatype = struct.unpack('>HBB', data[offset:offset + 4])
        if size < 4:
            break
        body = data[offset + 4:offset + size]
        if kind in (1, 5):                 # BGNLIB / BGNSTR: modification and access dates
            body = bytes(len(body))
        out.update(data[offset:offset + 4] + body)
        offset += size
        if kind == 4:                      # ENDLIB
            break
    return out.hexdigest()


def solver_record(job):
    """The effective EMX solve of a job: process / layer map / executable hashes, tool version,
    the full command line (run paths neutralised), frequencies, port definitions and the solved GDS."""
    run = str(job['run_dir'])
    argv = [str(a).replace(run, '<run>') for a in (job.get('emx_argv') or job.get('solver_argv') or [])]
    inputs = job['inputs']
    sha = lambda *names: next((inputs[n]['sha256'] for n in names if inputs.get(n)), None)     # other solvers have no process file / EMX binary
    record = dict(process_sha256=sha('process_file'), layer_map_sha256=inputs['layer_map']['sha256'],
                emx_sha256=sha('emx_executable', str(job.get('solver')) + '_executable'), strmout_sha256=inputs['strmout_executable']['sha256'],
                tool_version=(job.get('tool_version') or '')[:400], argv=argv, frequencies_hz=list(job['frequencies_hz']),
                definitions=job['ports']['definitions'],
                gds_sha256=gds_canonical_sha256(job['outputs']['gds']) if Path(job['outputs']['gds']).is_file() else None)
    segments = job.get('frequency_segments')
    if segments:
        record['frequency_segments'] = [dict(frequencies_hz=row['frequencies_hz'],
                                             argv=[str(arg).replace(run, '<run>') for arg in row['argv']],
                                             touchstone_sha256=row['output_sha256']['touchstone']) for row in segments]
    return record


def combined_fingerprint(inputs_fingerprint, solver_fingerprint):
    return digest(dict(inputs=inputs_fingerprint, solver=solver_fingerprint))


def job_fingerprint(job, result):
    """EM input fingerprint of what was actually extracted: the Passive_TOP geometry saved by the OA writer
    (verified against the OA readback), the EM cell's rings, and the job's own port contract."""
    assembly = job.get('assembly') or {}
    saved = json.loads(jobfiles.read_text_file(assembly['passive_geometry_file']))
    passive_geometry = saved.get('geometry', saved)
    if raw_digest(passive_geometry) != assembly['passive_oa_hash']:
        raise ValueError('The saved Passive_TOP geometry is not the written OA.')
    em_geometry = json.loads(jobfiles.read_text_file(assembly['em_geometry_file']))
    if raw_digest(em_geometry) != assembly['em_hash']:
        raise ValueError('The saved EM geometry is not the written EM cell.')
    ring_polys = [p for p in em_geometry['polygons'] if p.get('part') == 'ring' and not p.get('instance')]
    if digest(ring_polys) != digest(result['ring_geometry']['polygons']):
        raise ValueError('The extracted rings differ from the assembly rings.')
    ports = job['ports']
    returns = {}
    for row in ports['definitions']:
        if ':' in row['label']:
            returns[row['pin']] = row['label'].split(':', 1)[1]
    contract = em_contract(ports['signals'], ports['grounds'], ports['protocol'], returns,
                           [t['name'] for t in ports['terminals'] if t.get('contact') == 'bottom'],
                           ((job.get('connectivity_spec') or {}).get('expected') or {}).get('shared'))
    inputs = dict(passive=digest(passive_geometry), rings=result.get('ring_hash'), points=result['points'], ports=contract)
    return em_fingerprint(**{'passive_hash': inputs['passive'], 'rings_hash': inputs['rings'],
                             'points': inputs['points'], 'contract': contract}), inputs


def _connectivity_summary(result, job):
    """Real-metal connectivity of the assembly geometry and of the solved (streamed) EM GDS."""
    def brief(report):
        if not report:
            return None
        return dict(ok=report.get('ok'), method=report.get('method'), source=report.get('source'), reader=report.get('reader'),
                    windings={net: (report.get('nets') or {}).get(net, {}).get('components') for net in report.get('windings') or []},
                    dangling_vias=report.get('dangling_count'), problems=report.get('problems'))
    return dict(assembly=brief(result.get('connectivity')), em_gds=brief((job.get('gds_audit') or {}).get('connectivity')))


def check_job_outputs(job):
    """the GDS and Touchstone files are the ones the completed job froze (sha256)."""
    import emx_adapter
    frozen = job.get('output_sha256') or {}
    if job.get('status') != 'completed' or not frozen:
        raise ValueError('The EMX job has not completed (no frozen output hashes).')
    for key in ('gds', 'touchstone'):
        path = (job.get('outputs') or {}).get(key)
        if not path or not Path(path).is_file() or emx_adapter._hash(path) != frozen.get(key):
            raise ValueError('EMX output %s (%s) is not the file the job produced (sha256 differs or missing).' % (key, path))
    if (job.get('gds_audit') or {}).get('sha256') not in (None, frozen.get('gds')):
        raise ValueError('The audited GDS is not the solved GDS.')


def layer_bounds(result):
    """Per magnet, per conductor layer, the bounding box of its real metal (polygons and native via enclosures),
    in the Passive_TOP frame: ``{instance: {layer: [[x0, y0], [x1, y1]]}}`` (EM dependency keep-out filter)."""
    import magconn
    out = {}

    def add(instance, layer, points):
        if not instance:
            return
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        box = out.setdefault(instance, {}).get(layer)
        new = [[min(xs), min(ys)], [max(xs), max(ys)]]
        if box:
            new = [[min(box[0][0], new[0][0]), min(box[0][1], new[0][1])], [max(box[1][0], new[1][0]), max(box[1][1], new[1][1])]]
        out[instance][layer] = [[round(v, 6) for v in new[0]], [round(v, 6) for v in new[1]]]
    geometry = result.get('geometry') or {}
    for poly in geometry.get('polygons', []):
        add(poly.get('instance'), poly['layer'], poly['points'])
    for via in geometry.get('vias', []):
        for side in ('lower', 'upper'):
            add(via.get('instance'), via[side], magconn.via_box(via, side))
    return out


CONTACT_STRIP_MIN_PASSIVE_GAP_UM = 5.0
CONTACT_STRIP_WINDOW_FACTOR = 2          # exemption window: the pin box +- FACTOR x GAP (10 um) along the own leg
# The EM coupling of an Active top-metal contact structure to the Passive
# metal is negligible when its edge-to-edge distance is at least this much.  Distance (contact_clearance): from the
# structure minus its own connection-point box(es) to all Passive metal of the layer (own leg, other leg, leads, coil,
# other magnets, rings) except one exemption window on the own leg per connection point: the box extended along the
# leg (along its centre line, around corners) by this distance on both ends, across the full leg width.


def layer_metal(result):
    """Per magnet, per conductor layer, its real metal as polygons (Passive_TOP frame): geometry polygons and native via
    enclosures ``{instance: {layer: [points, ...]}}`` (contact-structure clearance)."""
    import magconn
    out = {}
    geometry = result.get('geometry') or {}
    for poly in geometry.get('polygons', []):
        if poly.get('instance'):
            out.setdefault(poly['instance'], {}).setdefault(poly['layer'], []).append(
                [[round(float(x), 6), round(float(y), 6)] for x, y in poly['points']])
    for via in geometry.get('vias', []):
        for side in ('lower', 'upper'):
            if via.get('instance'):
                out.setdefault(via['instance'], {}).setdefault(via[side], []).append(_rect_points(magconn.via_box(via, side)))
    return out


def _half_clip(poly, a, b, outside):
    """Sutherland-Hodgman against the line a->b: keep the left side (``outside`` False) or the right side."""
    def side(p):
        v = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        return -v if outside else v
    out = []
    for i in range(len(poly)):
        p, q = poly[i - 1], poly[i]
        sp, sq = side(p), side(q)
        if sq >= 0:
            if sp < 0:
                t = sp / (sp - sq)
                out.append([p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t])
            out.append(list(q))
        elif sp >= 0:
            t = sp / (sp - sq)
            out.append([p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t])
    return out


def _minus_convex(piece, window):
    """Convex ``piece`` minus convex ``window`` (any orientation) as convex pieces."""
    import magconn
    w = [list(map(float, p)) for p in window]
    if magconn.area(w) < 0:                           # signed: counter-clockwise windows
        w = w[::-1]
    out, rest = [], [list(map(float, p)) for p in piece]
    for i in range(len(w)):
        a, b = w[i - 1], w[i]
        outside = _half_clip(rest, a, b, True)
        if len(outside) >= 3 and polygon_area(outside) > 1e-9:
            out.append(outside)
        rest = _half_clip(rest, a, b, False)
        if len(rest) < 3:
            break
    return out


def leg_window(centerline, width, box, extend=None):
    """Exemption window of a connection-point box on its leg: convex polygons covering the leg (full width) from the
    box extended by ``extend`` along the centre line on both ends (around corners)."""
    extend = CONTACT_STRIP_WINDOW_FACTOR * CONTACT_STRIP_MIN_PASSIVE_GAP_UM if extend is None else extend
    pts = [list(map(float, p)) for p in centerline]
    segs = [(a, b, math.hypot(b[0] - a[0], b[1] - a[1])) for a, b in zip(pts, pts[1:]) if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-9]
    if not segs:
        return [box]
    cx, cy = (box[0][0] + box[2][0]) / 2.0, (box[0][1] + box[2][1]) / 2.0
    best, walked = None, 0.0
    for a, b, length in segs:
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        t = max(0.0, min(length, (cx - a[0]) * ux + (cy - a[1]) * uy))
        d = math.hypot(a[0] + ux * t - cx, a[1] + uy * t - cy)
        if best is None or d < best[0]:
            xs = [p[0] for p in box]; ys = [p[1] for p in box]
            half = (abs(ux) * (max(xs) - min(xs)) + abs(uy) * (max(ys) - min(ys))) / 2.0
            best = (d, walked + t, half)
        walked += length
    _d, s0, half = best
    lo, hi = s0 - half - extend, s0 + half + extend
    out, walked, w = [], 0.0, width / 2.0
    for a, b, length in segs:
        s_a, s_b = walked, walked + length
        walked += length
        t0, t1 = max(lo, s_a), min(hi, s_b)
        if t1 <= t0:
            continue
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        p = [a[0] + ux * (t0 - s_a), a[1] + uy * (t0 - s_a)]
        q = [a[0] + ux * (t1 - s_a), a[1] + uy * (t1 - s_a)]
        nx, ny = -uy * w, ux * w
        out.append([[p[0] + nx, p[1] + ny], [q[0] + nx, q[1] + ny], [q[0] - nx, q[1] - ny], [p[0] - nx, p[1] - ny]])
        if lo < s_b < hi and (a, b, length) is not segs[-1]:
            # the corner of the path: a square of the leg width (x 1.42 for 45 degree joins) around the vertex
            r = w * 1.42
            out.append([[b[0] - r, b[1] - r], [b[0] + r, b[1] - r], [b[0] + r, b[1] + r], [b[0] - r, b[1] + r]])
    return out or [box]


def contact_clearance(structure, cp_boxes, metal, windows, limit=None):
    """Smallest edge-to-edge distance (um) from ``structure`` minus ``cp_boxes`` (rectangles) to ``metal`` (polygons)
    minus ``windows`` (convex polygons); None when nothing of the structure is left (it is its connection point)."""
    import magconn
    # search range (not the criterion): distances up to this are reported exactly, beyond it the result is inf
    limit = 10 * CONTACT_STRIP_MIN_PASSIVE_GAP_UM if limit is None else limit
    sources = [geo._bbox(structure)]
    for cp in cp_boxes:
        c = geo._bbox(cp)
        nxt = []
        for x0, y0, x1, y1 in sources:
            ix0, iy0, ix1, iy1 = max(x0, c[0]), max(y0, c[1]), min(x1, c[2]), min(y1, c[3])
            if ix1 <= ix0 or iy1 <= iy0:
                nxt.append((x0, y0, x1, y1))
                continue
            for part in ((x0, y0, ix0, y1), (ix1, y0, x1, y1), (ix0, y0, ix1, iy0), (ix0, iy1, ix1, y1)):
                if part[2] - part[0] > 1e-9 and part[3] - part[1] > 1e-9:
                    nxt.append(part)
        sources = nxt
    if not sources:
        return None
    rects = [[[x0, y0], [x1, y0], [x1, y1], [x0, y1]] for x0, y0, x1, y1 in sources]
    sbox = (min(r[0][0] for r in rects), min(r[0][1] for r in rects), max(r[2][0] for r in rects), max(r[2][1] for r in rects))
    best = None
    for poly in metal:
        pb = geo._bbox(poly)
        if geo._bbox_distance(pb, sbox) > limit + 1.0:
            continue
        pieces = [[list(p) for p in q] for q in magconn.trapezoids(poly)]
        for window in windows:
            wb = geo._bbox(window)
            nxt = []
            for piece in pieces:
                if geo._bbox_distance(geo._bbox(piece), wb) > 0:
                    nxt.append(piece)
                else:
                    nxt.extend(_minus_convex(piece, window))
            pieces = nxt
        for piece in pieces:
            for rect in rects:
                if geo._bbox_distance(geo._bbox(piece), geo._bbox(rect)) > limit + 1.0:
                    continue
                d = geo.polygon_distance(piece, rect)
                if best is None or d < best:
                    best = d
    return float('inf') if best is None else best


def clearance_excludes(clearance):
    """Excluded from the EM dependency (and a valid contact strip): clearance strictly greater than the limit on the
    integer nm grid (exactly 5.000 um counts); nothing left beside the pin, or no metal in reach, is excluded."""
    if clearance is None or clearance == float('inf'):
        return True
    return int(round(clearance * 1000)) > int(round(CONTACT_STRIP_MIN_PASSIVE_GAP_UM * 1000))


def nport_metadata(job, result):
    """Port table of an EMX run of the assembly (flux.assembly.nport.v1): SNP port i (1-based) <-> pin."""
    check_job_outputs(job)
    result = dict(result, em=verified_em(result))
    by_name = {}
    for pin in result['pins']:
        by_name.setdefault(pin['name'], []).append(pin)
    records = result['instances']
    hashes = {r['name']: r['geometry_hash'] for r in records}
    ports = []
    for index, name in enumerate(job['ports']['signals'], 1):
        rows = by_name[name]
        first = rows[0]
        terminal = next(t for t in job['ports']['terminals'] if t['name'] == name)
        internal = all(region['access_direction'] == 'internal' for region in terminal['regions'])
        ports.append(dict(index=index, solver_name='P{:03d}'.format(index - 1), name=name, instance=first['instance'],
                          leg=first['leg'] or (first['source_name'] if any(l['leg'] == first['source_name'] for r in records
                                                                            if r['name'] == first['instance'] for l in r['legs']) else None),
                          role=first['role'], layer=first['layer'], net=first['net'], center=first['center'],
                          from_root_um=_from_root(first, records), figures=len(rows), bboxes=[row['bbox'] for row in rows],
                          emx_port='internal' if internal else 'edge', contact=terminal.get('contact') or first.get('contact'),
                          magnet_hash=hashes.get(first['instance'])))
    em_ports = {}
    for port in result['em']['ports']:
        em_ports.setdefault(port['name'], []).append(port)
    grounds = [dict(name=name, roles=sorted({p.get('ring_role') or p.get('role') or 'ground' for p in em_ports.get(name, [])}),
                    layers=sorted({p['layer'] for p in em_ports.get(name, [])})) for name in job['ports']['grounds']]
    instances = [dict(name=r['name'], model=r['model'], center_tap=r.get('center_tap'), no_connect=r.get('no_connect', []),
                      origin=r['origin'], orientation=r['orientation'], geometry_hash=r['geometry_hash'],
                      legs=[dict(leg=l['leg'], layer=l['layer'], width_um=l['width'], length_um=l['length_um'],
                                 root=l['root'], free_end=l['free_end']) for l in r['legs']]) for r in records]
    outputs = job.get('outputs', {})
    inputs_fingerprint, inputs = job_fingerprint(job, result)
    solver = solver_record(job)
    solver_fingerprint = digest(solver)
    # (how the process file was found is no part of the fingerprints: the same file is the same solve)
    found = dict(process=copy.deepcopy(job['process'])) if job.get('process') else {}
    return dict(found, schema=NPORT_SCHEMA, cell=job['source']['cell'], library=job['source']['library'],
                passive_cell=(job.get('assembly') or {}).get('passive_cell'),
                fingerprint=combined_fingerprint(inputs_fingerprint, solver_fingerprint), inputs_fingerprint=inputs_fingerprint,
                interface_sections=result.get('interface_sections'), em_dep_hash=result.get('em_dep_hash'),
                connectivity=_connectivity_summary(result, job),
                **({'joined': copy.deepcopy(result['joined'])} if result.get('joined') else {}),
                fingerprint_inputs=inputs, solver=solver, solver_fingerprint=solver_fingerprint,
                touchstone=outputs.get('touchstone'), touchstone_sha256=(job.get('output_sha256') or {}).get('touchstone'),
                port_count=len(ports), ports=ports, grounds=grounds, instances=instances,
                ground_protocol=job['ports']['protocol'], return_map=result['em'].get('return_map'),
                reference=result['reference'], emx_reference=job['ports']['reference'],
                assembly_hash=result['geometry_hash'], ring_hash=result.get('ring_hash'),
                magnet_hashes=hashes, frequencies_hz=job['frequencies_hz'],
                q_pairs=winding_pairs(dict(result, em=dict(result['em'], signals=job['ports']['signals']))),
                port_numerics=job.get('effective_settings', {}).get('port_numerics'),
                settings=dict(job.get('effective_settings', {})))


def pair_metrics(touchstone, metadata, pairs, couplings=(), ground=None):
    """L (nH) / Q between pin pairs and k between two pairs, every other port open.

    ``ground``: pins AC-grounded before the open-circuit metrics.  Default (None): the CT / TAP pins of the
    metadata (leg CTAP or role tap) that are not part of a pair -- a CT is AC ground in the circuit, and with it
    open the open-circuit Z of the floating winding is ill-conditioned; the CT-open values are
    added as ``<key>|ct_open``.  Every frequency carries ``cond_open_z`` (information only) and
    ``untrusted`` (true only for a singular point without values), and ``ground``.  A singular point is skipped.
    """
    import emx_adapter
    import emx_search
    signals = [port['name'] for port in metadata['ports']]
    network = emx_adapter.read_touchstone(touchstone, len(signals))
    if ground is None:
        used = {pin for pair in pairs for pin in pair} | {pin for c in couplings for pair in c for pin in pair}
        ground = [p['name'] for p in metadata['ports'] if (p.get('leg') == 'CTAP' or p.get('role') == 'tap') and p['name'] not in used]
    specs = []
    for pair in pairs:
        for metric in ('L', 'Q'):
            spec = dict(metric=metric, pins=list(pair))
            specs.append(dict(key=emx_search.metric_key(spec), metric=metric, pins=list(pair)))
    for first, second in couplings:
        spec = dict(metric='k', pins=list(first) + list(second))
        specs.append(dict(key=emx_search.metric_key(spec), metric='k', pins=spec['pins']))

    def summarize(net, names):
        ports = dict(signals=names, grounds=[g['name'] for g in metadata['grounds']], protocol=metadata['ground_protocol'],
                     terminals=[dict(name=name) for name in names])
        summary = emx_adapter.summarize_network(net, ports, specs)
        if summary.get('pin_metric_errors'):
            raise ValueError('Unknown pins: %s' % summary['pin_metric_errors'])
        return {row['frequency_hz']: row for row in summary['samples']}
    opened = summarize(network, signals)
    if ground:
        keep = [i for i, name in enumerate(signals) if name not in ground]
        reduced_rows, failed = [], {}
        for row in network['rows']:
            s_red, why = _ground_ports(row['s'], keep, network['reference_ohms'])
            if why:
                failed[row['frequency_hz']] = why
            reduced_rows.append(dict(row, s=s_red))
        reduced = dict(network, port_count=len(keep), rows=reduced_rows)
        grounded = summarize(reduced, [signals[i] for i in keep])
        for f, why in failed.items():
            # a singular reduction gives no metric, never L = Q = 0 as if trusted.
            grounded[f] = dict(grounded[f], skipped=why, untrusted=True,
                               pin_metrics={key: None for key in (grounded[f].get('pin_metrics') or {})})
    out = {}
    for f, row in opened.items():
        main = grounded[f] if ground else row
        values = dict(main.get('pin_metrics') or {})
        # cond_1(I - S) is information only for assemblies (S3 port numerics raise it on accurate
        # results); only a point without values (singular) is untrusted.  Trust is nport_checks' R(f) / companion test.
        values.update(cond_open_z=main.get('cond_open_z'), untrusted=bool(main.get('skipped')), ground=list(ground))
        if main.get('skipped'):
            values['skipped'] = main['skipped']
        if ground:
            values.update({key + '|ct_open': value for key, value in (row.get('pin_metrics') or {}).items()})
            values['cond_open_z|ct_open'] = row.get('cond_open_z')
            values['untrusted|ct_open'] = bool(row.get('skipped'))
        out[f] = values
    return out


def _ground_ports(s, keep, z0):
    """(S of the network with every port not in ``keep`` short-circuited (AC ground), None) or (zeros, reason)."""
    import emx_adapter
    n = len(s)
    if n == len(keep):
        return s, None
    eye = [[complex(i == j) for j in range(n)] for i in range(n)]
    try:
        inv = emx_adapter._inverse([[eye[i][j] + s[i][j] for j in range(n)] for i in range(n)])
    except ValueError:
        return [[0j] * len(keep) for _ in keep], 'I + S is singular: the grounded-CT network has no admittance form here'
    # Y = (I - S)(I + S)^-1 / z0; shorted ports drop out of Y; back to S of the kept ports.
    y = [[sum((eye[i][k] - s[i][k]) * inv[k][j] for k in range(n)) / z0 for j in range(n)] for i in range(n)]
    yk = [[y[i][j] for j in keep] for i in keep]
    m = len(keep)
    e = [[complex(i == j) for j in range(m)] for i in range(m)]
    a = [[e[i][j] + z0 * yk[i][j] for j in range(m)] for i in range(m)]
    b = [[e[i][j] - z0 * yk[i][j] for j in range(m)] for i in range(m)]
    try:
        ia = emx_adapter._inverse(a)
    except ValueError:
        return [[0j] * m for _ in range(m)], 'the reduced network is singular'
    return [[sum(b[i][k] * ia[k][j] for k in range(m)) for j in range(m)] for i in range(m)], None
