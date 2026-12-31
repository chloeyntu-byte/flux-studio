"""vco.interface.v1 (draft): the Flux side of the Active_TOP / Passive_TOP interface file.

The file is owned by the layout generator (hierarchy contract section 6); every party
writes only its own section.  Flux reads ``active`` (connection points, leg
constraints) and ``top_assembly`` (Passive_TOP placement, GND ring) and writes
only ``passive``.  Field list: docs/INTERFACE_V1_DRAFT.md (draft, may change).

    iface = json.load(open('interface.json'))
    asm = interface_v1.assembly_from_interface(iface)           # -> flux_api.generate_assembly
    out = flux_api.generate_assembly(asm, technology)
    problems = interface_v1.check_constraints(iface, out)
    new = interface_v1.write_passive(iface, out, nport=metadata)  # passive section only
"""
import copy
from pathlib import Path
import json
import math

from _vendor.vco_shared import edautil, vcoif
import edition_data
import geometry
import layer_roles
import leg_branches
import passive_join
import passive_top
import structure_rules

SCHEMA = 'vco.interface.v1'
PASSIVE = 'passive'
FOREIGN = ('active', 'top', 'top_assembly')


def _frame(iface):
    """TOP -> Passive_TOP frame (Passive_TOP placement from top_assembly)."""
    top = iface.get('top_assembly') or {}
    return passive_top.Transform(top.get('passive_origin', [0, 0]), top.get('passive_orientation', 'R0'))


def _check(iface):
    if not isinstance(iface, dict) or iface.get('schema') != SCHEMA:
        raise ValueError('Not a %s interface file.' % SCHEMA)


def read_connection_points(iface):
    """``{magnet: {leg: [leg pin rows]}}`` from the Active section, in the Passive_TOP frame.

    Each row is ``{name, at_top: [x, y], length, layer?, contact?, bbox_top?}``; ``at_top`` (and the pin
    rectangle ``bbox_top``) are converted from the TOP frame to the Passive_TOP cell frame.
    """
    _check(iface)
    frame = _frame(iface)
    out = {}
    active = iface.get('active') or {}
    mode = vcoif.check_pin_mode(iface)      # the pin-mode format rule (shared package): raises the first problem
    centered = mode == 'contact_center_1um'
    for point in active.get('connection_points', []):
        magnet, leg = point.get('magnet'), point.get('leg')
        row = dict(name=point['name'], at_top=frame.inverse_point(point['at']), length=float(point.get('pin_length_um', 1.0)))
        for key in ('layer', 'contact'):
            if point.get(key) is not None:
                row[key] = point[key]
        rects = point.get('rects') or ([point['bbox']] if point.get('bbox') is not None else [])
        if centered:
            row['centered_contact'] = True
        if not rects:
            out.setdefault(magnet, {}).setdefault(leg, []).append(row)
        for rect in rects:
            # vco.interface.v1 (final): the pin rectangle(s) Active lands on; Flux draws one pin figure on each
            # (the downstream check accepts rectangle by rectangle).
            out.setdefault(magnet, {}).setdefault(leg, []).append(dict(row, bbox_top=_inverse_box(frame, rect)))
    return out


def _ring_item(record, role, frame):
    item = {k: copy.deepcopy(record[k]) for k in ('width', 'layer', 'layers', 'pin', 'net', 'encloses') if k in record}
    item['outer'] = _inverse_box(frame, record['outer'])
    item['role'] = role
    if record.get('segments'):
        # vco.interface.v1 / layout generator 1.9.0: a ring with openings is its list of segments (rectangles); openings
        # and connectivity are information.  The EM ring is drawn from the segments.
        item['segments'] = [_inverse_box(frame, seg) for seg in record['segments']]
    elif any(isinstance(o, dict) and o.get('cut') for o in record.get('openings') or []):
        # Only the openings given: their cut boxes (the layout generator writes [x0, y0, x1, y1]) are removed from the frame.
        item['gaps'] = [_inverse_box(frame, o['cut']) for o in record['openings'] if isinstance(o, dict) and o.get('cut')]
    elif record.get('gaps'):
        # Former draft field (frame + gaps), kept for compatibility.
        item['gaps'] = [dict(g, bbox=_inverse_box(frame, g['bbox'])) if isinstance(g, dict) else _inverse_box(frame, g)
                        for g in record['gaps']]
    return item


def rings(iface):
    """The TOP context rings in the Passive_TOP frame (assembly ``rings`` input).

    ``top_assembly.gnd_ring`` (role ``gnd``) and ``top_assembly.vdd_ring`` (role
    ``vdd_ac_ground``: the VDD ring is an AC ground conductor in EM), each with its
    own layer(s), outer box, width, pin and net.
    """
    _check(iface)
    frame = _frame(iface)
    out = []
    for key, role in (('gnd_ring', 'gnd'), ('vdd_ring', 'vdd_ac_ground')):
        record = (iface.get('top_assembly') or {}).get(key)
        if record:
            out.append(_ring_item(record, role, frame))
    return out


def ring(iface):
    """The GND ring alone (assembly ``ring`` input), or None."""
    return next((item for item in rings(iface) if item['role'] == 'gnd'), None)


def _box2(box):
    """A rectangle as [[x0, y0], [x1, y1]] from that form or the layout generator's four-coordinate [x0, y0, x1, y1]."""
    return vcoif.box2(box)


def _inverse_box(frame, box):
    box = _box2(box)
    p, q = frame.inverse_point(box[0]), frame.inverse_point(box[1])
    return [[min(p[0], q[0]), min(p[1], q[1])], [max(p[0], q[0]), max(p[1], q[1])]]


def leg_overrides(iface, magnet):
    """Legs Active fixes (contract section 14): ``{leg: {path, width?, min_width?}}`` in the Passive_TOP frame.

    ``path_um`` (root to free end, 90/45 degree corners) is drawn as given; a straight leg with ``x_span_um``
    runs from the coil side of ``root_box`` to ``farthest_point_y_um`` centred on the span, as wide as the span
    (the leg width is independent of the coil width).  Without either the generated leg is kept.
    """
    frame = _frame(iface)
    out = {}
    for item in (iface.get('active') or {}).get('legs', []):
        if item.get('magnet') != magnet:
            continue
        spec = {}
        if item.get('path_um'):
            spec['path'] = [frame.inverse_point(p) for p in item['path_um']]
            if item.get('width_um'):
                spec['width'] = float(item['width_um'])
            else:
                # A polyline leg runs along Active M9 buses (G36): it is as wide as the Active landing rectangles on it
                # (their smaller side), never below min_width_um, so it overlaps Active M9 only at its points.
                rects = [_box2(r) for p in (iface.get('active') or {}).get('connection_points', [])
                         if p.get('magnet') == magnet and p.get('leg') == item['leg']
                         for r in (p.get('contact_rects') or p.get('rects') or ([p['bbox']] if p.get('bbox') else []))]
                def across(r):
                    # Width of the rectangle projected on the normal of the segment it sits on (a 4 x 4
                    # landing on a 45-degree run needs 5.66 um): the nearest one -- a wide landing can also be within
                    # its own width of a parallel or corner segment it does not touch.
                    cx, cy = (r[0][0] + r[1][0]) / 2, (r[0][1] + r[1][1]) / 2
                    w, h = abs(r[1][0] - r[0][0]), abs(r[1][1] - r[0][1])
                    best = None
                    for a, b in zip(item['path_um'], item['path_um'][1:]):
                        dx, dy = b[0] - a[0], b[1] - a[1]
                        span = (dx * dx + dy * dy) ** 0.5
                        if span <= 1e-9:
                            continue
                        t = ((cx - a[0]) * dx + (cy - a[1]) * dy) / span
                        off = abs((cx - a[0]) * dy - (cy - a[1]) * dx) / span
                        if -1e-6 <= t <= span + 1e-6 and off <= max(w, h) and (best is None or off < best[0] - 1e-6):
                            # Twice the largest normal distance of the landing's corners from the centre
                            # line, so an off-centre landing (along the normal) stays on the leg metal.
                            corners = [(x, y) for x in (r[0][0], r[1][0]) for y in (r[0][1], r[1][1])]
                            far = max(abs((x - a[0]) * dy - (y - a[1]) * dx) / span for x, y in corners)
                            best = (off, math.ceil(2 * far * 1e6 - 1e-3) / 1e6)
                    return best and best[1]
                widths = [w for w in (across(r) for r in rects) if w]
                if widths:
                    spec['width'] = max(max(widths), float(item.get('min_width_um') or 0.0))
        elif item.get('x_span_um') and item.get('root_box') and item.get('farthest_point_y_um') is not None:
            x0, x1 = sorted(float(v) for v in item['x_span_um'])
            (bx0, by0), (bx1, by1) = item['root_box']
            down = item.get('direction', 'down') == 'down'
            root_y = max(by0, by1) if down else min(by0, by1)
            cx = round((x0 + x1) / 2, 9)
            spec['path'] = [frame.inverse_point([cx, root_y]), frame.inverse_point([cx, float(item['farthest_point_y_um'])])]
            spec['width'] = round(x1 - x0, 9)
        else:
            continue
        if item.get('min_width_um') is not None:
            spec['min_width'] = float(item['min_width_um'])
        out[item['leg']] = spec
    return out or None


def pgs_risers(iface, magnets, with_pgs=None):
    """PGS_GND leads (contract 15(b), G42): ``{magnet: riser spec}``.

    top_assembly.pgs_ground.pins: one lead per pin box, from the PGS centre of the magnet whose coil centre is
    nearest, to the box edge facing away from the coil (the box lies on the ring inner edge; a box beside the coil on
    its horizontal axis gets a straight sideways lead); width = the TOP
    stack on the pin layer (else 2 um); the pin is the declared box.  Without pgs_ground, the PGS_GND top
    connection point (its box and layer) is used the same way; without either, the former rule (lead along the
    main coil axis to the landing strip).  Every declared box is also an assembly check (check_boxes).
    """
    top = iface.get('top_assembly') or {}
    frame = _frame(iface)
    placements = {m['name']: m for m in (iface.get(PASSIVE) or {}).get('magnets', [])}
    frames = {name: passive_top.Transform(placements.get(name, {}).get('origin', [0, 0]),
                                         placements.get(name, {}).get('orientation', 'R0')) for name in magnets}
    origins = {name: transform.point([0, 0]) for name, transform in frames.items()}
    ground = top.get('pgs_ground') or {}
    route = layer_roles.ground_route(iface.get('layer_rules'))       # the PDK's ground_route use, else M2
    point = next((p for p in top.get('connection_points', []) if p.get('name') == 'PGS_GND'), None)
    if ground.get('pins'):
        layer, boxes = ground.get('pin_layer', route), [_inverse_box(frame, box) for box in ground['pins']]
        stack = [_inverse_box(frame, item['bbox']) for item in ground.get('stack') or [] if item.get('layer') == layer]
        pin_length = float(ground.get('pin_length_um', 2.0))
    elif point and (point.get('rects') or point.get('bbox')):
        layer, boxes = point.get('layer', route), [_inverse_box(frame, box) for box in (point.get('rects') or [point['bbox']])]
        stack, pin_length = [], 2.0
    else:
        gnd = top.get('gnd_ring')
        if not gnd or not magnets:
            return {}
        outer = _box2(gnd['outer'])
        inner = _box2(gnd.get('inner')) or [[outer[0][0] + gnd['width'], outer[0][1] + gnd['width']],
                                           [outer[1][0] - gnd['width'], outer[1][1] - gnd['width']]]
        strip = float((top.get('vss_landing') or {}).get('landing_strip_um') or 0.0)
        pool = [m for m in magnets if with_pgs is None or m in with_pgs]
        if not pool:
            return {}
        landing_y = round(max(inner[0][1], inner[1][1]) - strip, 9)
        magnet = min(pool, key=lambda m: abs(frame.point(origins.get(m, [0, 0]))[1] - landing_y))
        axis_x = frame.point(origins.get(magnet, [0, 0]))[0]
        end = frame.inverse_point([axis_x, landing_y])
        return {magnet: dict(to=end, layer=route, width=2.0, pin_length=2.0)}
    risers = {}
    pool = [m for m in origins if with_pgs is None or m in with_pgs] or list(origins)
    centres = [[(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2] for b in boxes]
    def dist(c, m):
        return ((c[0] - origins[m][0]) ** 2 + (c[1] - origins[m][1]) ** 2) ** 0.5
    if not pool:
        raise ValueError('The TOP declares PGS ground pins without any magnets.')
    # Assign the nearest unused magnet first so each shield can get its own lead. Pick the nearest shield for
    # extra figures when the same terminal is represented by more than one box.
    available = set(pool)
    choice = {}
    for _, index, magnet in sorted((dist(c, m), index, m) for index, c in enumerate(centres) for m in pool):
        if index not in choice and magnet in available:
            choice[index] = magnet
            available.remove(magnet)
    for index, (box, centre) in enumerate(zip(boxes, centres)):
        magnet = choice.get(index) or min(pool, key=lambda m: dist(centre, m))
        transform = frames[magnet]
        cx, cy = transform.inverse_point(centre)
        local_box = _inverse_box(transform, box)
        local_stack = [_inverse_box(transform, b) for b in stack]
        # A pin beside the coil on its horizontal axis: the lead runs straight sideways (along x), else along y.
        u = 0 if abs(cx) > abs(cy) and abs(cy) < 1e-6 else 1
        v = 1 - u
        across = (cx, cy)[v] if u else 0.0
        far = local_box[1][u] if (cx, cy)[u] >= 0 else local_box[0][u]
        near_stack = [b for b in local_stack if b[0][u] - 10 <= far <= b[1][u] + 10 and b[0][v] <= across <= b[1][v]]
        width = max([b[1][v] - b[0][v] for b in near_stack] +
                    [local_box[1][v] - local_box[0][v], 2.0 if not near_stack else 0.0])
        spec = risers.setdefault(magnet, dict(to=transform.point([across, far] if u else [far, across]), layer=layer, width=width, pin_length=pin_length,
                                              pin_boxes=[], check_boxes=[]))
        spec['pin_boxes'].append(box)
        spec['check_boxes'].append(dict(layer=layer, bbox=box))
    return risers


def recorded_tap_landings(iface, magnet, design):
    """Internal TAP contacts recorded by the same assembled interface and its Active."""
    p = design.get('parameters') or {}
    passive = iface.get(PASSIVE) or {}
    rule = structure_rules.hook(design.get('model'), 'records_tap_landings')
    if not (rule and rule(p)) or not passive.get('assembly_hash') or not magnet.get('geometry_hash'):
        return {}
    place = passive_top.Transform(magnet.get('origin', [0, 0]), magnet.get('orientation', 'R0'))
    frame = _frame(iface)
    pins = {pin['name']: pin for pin in passive.get('pins') or []}
    landings = {}
    for point in (iface.get('active') or {}).get('connection_points') or []:
        leg = point.get('leg')
        if point.get('magnet') != magnet['name'] or leg not in ('PCT', 'SCT'):
            continue
        pin = pins.get(point['name'], {})
        if pin.get('center') == point.get('at') and pin.get('bbox') == point.get('bbox') and pin.get('center'):
            landings[leg] = place.inverse_point(frame.inverse_point(pin['center']))
    return landings


def assembly_from_interface(iface, designs=None, options=None, extend_legs=True):
    """A ``flux.assembly.v1`` input from the interface file.

    Magnets (design, origin, orientation) come from ``passive.magnets``;
    ``designs`` (``{magnet: design}``) replaces them (e.g. a new optimizer
    candidate).  Connection points become absolute leg pins (``at_top``);
    the legs are lengthened when a point lies past the free end (Passive may
    lengthen, contract v0.2 section 10.4).
    """
    iface = standard_legs(iface)
    _check(iface)
    points = read_connection_points(iface)
    passive = iface.get(PASSIVE) or {}
    magnets = {m['name']: m for m in passive.get('magnets', [])}
    if len(magnets) != len(passive.get('magnets', [])):
        raise ValueError('The interface lists duplicate magnet names.')
    for name in designs or {}:
        magnets.setdefault(name, dict(name=name, origin=[0, 0], orientation='R0'))
    instances = []
    branches = leg_branches.rows((iface.get('active') or {}).get('leg_branches'))
    frame = _frame(iface)
    for name, magnet in magnets.items():
        design = copy.deepcopy((designs or {}).get(name) or magnet_design(magnet))
        if design is None:
            raise ValueError('Magnet %s has no Flux design.' % name)
        if not (designs or {}).get(name) and isinstance(design.get('parameters'), dict):
            geometry.fill_former_extents(design['parameters'])     # a file from before the automatic sizes
        instances.append(dict(name=name, design=design, origin=magnet.get('origin', [0, 0]),
                              orientation=magnet.get('orientation', 'R0'),
                              leg_pins=points.get(name), extend_legs=extend_legs,
                              legs=leg_overrides(iface, name)))
        mine = [dict(row, path_um=[frame.inverse_point(p) for p in row['path_um']]) for row in branches if row['magnet'] == name]
        if mine:
            instances[-1]['leg_branches'] = mine
        if name not in (designs or {}):
            landings = recorded_tap_landings(iface, magnet, design)
            if landings:
                instances[-1]['recorded_tap_landings'] = landings
    with_pgs = {i['name'] for i in instances if (i['design'].get('parameters') or {}).get('pgs_enabled', True) is not False}
    risers = pgs_risers(iface, [i['name'] for i in instances], with_pgs)
    for instance in instances:
        spec = risers.get(instance['name'])
        # Only a magnet with a PGS gets the lead (Flux default: pgs_enabled true); a declared pin without a PGS behind
        # it is reported by the assembly check (check_boxes).
        if spec and (instance['design'].get('parameters') or {}).get('pgs_enabled', True) is not False:
            instance['pgs_riser'] = spec
        elif spec:
            instance['pgs_check_boxes'] = spec.get('check_boxes', [])
    unknown = sorted((set(points) | {row['magnet'] for row in branches}) - set(magnets))
    if unknown:
        raise ValueError('Connection points name unknown magnets: %s.' % ', '.join(unknown))
    out = dict(schema=passive_top.SCHEMA, cell=passive.get('cell') or ((iface.get('top') or {}).get('cell', 'TOP') + '_PASSIVE'),
               instances=instances, rings=rings(iface), constraints=constraints(iface))
    # Contract mode: declared connection points only (no default/TAP pins), ring return, contract constraints.
    defaults = {'contract': True}
    if not any(ring['role'] == 'gnd' for ring in out['rings']):
        defaults['reference'] = 'fixed'
    out['options'] = dict(defaults, **(options or {}))
    # Active leg requirements (min length / width / gap) are inputs too, and the interface sections the
    # assembly comes from (written to the EM record only from an EMX solve).
    active = iface.get('active') or {}
    out['interface_constraints'] = dict(legs=copy.deepcopy(active.get('legs') or []), leg_gaps=copy.deepcopy(active.get('leg_gaps') or []))
    # vco.interface.v1 section_hash (top-level revision / hash dropped), as the design tool's stale-section check recomputes it.
    out['interface_sections'] = present_sections(iface)
    if passive.get('joined'):
        out['joined'] = copy.deepcopy(passive['joined'])       # terminals of nets only magnets share (split.joined)
    out['em_dependency_source'] = em_dependency_source(iface)
    notes = provisional_notes(iface)
    if notes:
        out['interface_warnings'] = notes      # carried into the assembly result warnings; no hashed input
    return out


def magnet_design(magnet):
    """Flux design of an interface magnet: ``design`` (former form) or the contract section 27 form (``structure``,
    ``params``, ``layers``, ``pgs``, ``ring``; passive_registry.magnet_design)."""
    import passive_registry
    return passive_registry.magnet_design(magnet)


def standard_legs(iface):
    """Contract section 27: ``active`` may name legs by standard port (P, N, CT, P1 ... SCT) instead of the Flux pin
    ID.  Returns ``iface`` itself when every leg is already a pin ID (all former files), else a copy with the
    standard names of ``connection_points[].leg``, ``legs[].leg`` and ``leg_gaps[].legs`` resolved through the
    structure registry -- so both spellings give the same assembly and the same EM dependency."""
    import passive_registry
    active = (iface or {}).get('active') if isinstance(iface, dict) else None
    if not isinstance(active, dict):
        return iface
    structures = {}
    for magnet in ((iface.get(PASSIVE) or {}).get('magnets') or []):
        if not isinstance(magnet, dict):
            continue
        model = magnet.get('structure') or (magnet.get('design') or {}).get('model')
        if model in passive_registry.STRUCTURE_DATA:
            structures[magnet.get('name')] = model

    def resolve(magnet, leg):
        model = structures.get(magnet)
        return passive_registry.resolve_leg(model, leg) if model and isinstance(leg, str) else leg
    changed = any(resolve(item.get('magnet'), item.get('leg')) != item.get('leg')
                  for key in ('connection_points', 'legs', 'leg_branches') for item in active.get(key) or [] if isinstance(item, dict))
    changed = changed or any(resolve(item.get('magnet'), leg) != leg for item in active.get('leg_gaps') or []
                             if isinstance(item, dict) for leg in item.get('legs') or [])
    if not changed:
        return iface
    out = copy.deepcopy(iface)
    for key in ('connection_points', 'legs', 'leg_branches'):
        for item in out['active'].get(key) or []:
            if isinstance(item, dict) and 'leg' in item:
                item['leg'] = resolve(item.get('magnet'), item['leg'])
    for item in out['active'].get('leg_gaps') or []:
        if isinstance(item, dict) and isinstance(item.get('legs'), list):
            item['legs'] = [resolve(item.get('magnet'), leg) for leg in item['legs']]
    return out


def constraints(iface):
    """Assembly ``constraints`` from the file (contract section 13.2), in the Passive_TOP frame.

    Legs on M9 only, nothing of Passive on M1-M7 under the legs (the 9-metal convention; with a top-level ``layer_rules`` block:
    its ``uses.leg_layers`` and ``leg_keepout_below``; ``active.layer_rules`` still overrides both), Active keep-outs
    (``active.keepouts``, e.g. the Lim M8 bridge under the legs), Passive's declared
    areas (``passive.declared_areas``, e.g. an M8 leg widening) and the minimum leg
    widths (``active.legs[].min_width_um`` and ``connection_points[].min_leg_width_um``).
    """
    iface = standard_legs(iface)
    _check(iface)
    frame = _frame(iface)
    active, passive = iface.get('active') or {}, iface.get(PASSIVE) or {}
    out = {}     # no process default: without layer rules the assembly takes the technology's contract_roles, else no leg-layer constraint
    # The PDK's leg layer / leg keep-out from the top-level layer_rules (the layout generator's roles file; no hashed
    # section).  A 9-metal stack gets M9 / M1-M7 here (the live interfaces carry them in active.layer_rules).  It reaches the EM record
    # through the assembly (constraints are in assembly_inputs_hash), not as a field of the EM dependency.
    out.update(layer_roles.contract_constraints(iface.get('layer_rules')))
    out.update({k: v for k, v in (active.get('layer_rules') or {}).items() if k in ('leg_layers', 'leg_shadow_layers')})
    out['keepouts'] = [dict(item, bbox=_inverse_box(frame, item['bbox'])) for item in active.get('keepouts', [])]
    # The layout generator classifies against its temporary Passive. Re-evaluate the §19 marking against the assembled geometry,
    # while still enforcing the physical clearances.  The marking is the explicit ``keepouts[].provisional`` field; an
    # old file without it keeps the former inference from the owner tag (see provisional_notes for its warning).
    if _infers_provisional(iface):
        for item in out['keepouts']:
            if 'provisional' not in item:
                item['provisional'] = True
    if active.get('pin_mode') == 'contact_center_1um':
        out['contact_regions'] = [dict(name=point['name'], instance=point['magnet'], leg=point['leg'],
                                       layer=point['layer'], bbox=_inverse_box(frame, box))
                                  for point in active.get('connection_points', [])
                                  for box in point['contact_rects']]
    out['passive_areas'] = [dict(item, bbox=_inverse_box(frame, item['bbox'])) for item in passive.get('declared_areas', [])]
    widths = {}
    for item in active.get('legs', []):
        if item.get('min_width_um') is not None:
            key = (item['magnet'], item['leg'])
            widths[key] = max(widths.get(key, 0.0), float(item['min_width_um']))
    for point in active.get('connection_points', []):
        if point.get('min_leg_width_um') is not None:
            key = (point['magnet'], point['leg'])
            widths[key] = max(widths.get(key, 0.0), float(point['min_leg_width_um']))
    out['min_leg_width'] = [dict(magnet=m, leg=leg, min_width_um=v) for (m, leg), v in sorted(widths.items())]
    return out


def _infers_provisional(iface):
    return str(((iface or {}).get(PASSIVE) or {}).get('owner', '')).split(' ', 1)[0] == 'layout-gen'


def provisional_notes(iface):
    """Warnings for keep-outs whose ``provisional`` is inferred from ``passive.owner`` (the layout generator's tag) because the file has no
    explicit field.  Newer files write ``keepouts[].provisional`` and are not inferred."""
    if not _infers_provisional(iface):
        return []
    names = [str(item.get('name', index)) for index, item in enumerate(((iface.get('active') or {}).get('keepouts')) or [])
             if isinstance(item, dict) and 'provisional' not in item]
    if not names:
        return []
    return [dict(part='assembly', code='interface_provisional_inferred', fields=['active.keepouts'],
                 message='%d keep-out(s) have no explicit provisional field; marked provisional from passive.owner (%s). '
                         'Write keepouts[].provisional instead.' % (len(names), str(iface[PASSIVE].get('owner'))[:40]))]


def check_constraints(iface, result):
    """Active-side leg constraints (min length / width / gap) against an assembly result."""
    iface = standard_legs(iface)
    problems = []
    legs = {(m['name'], leg['leg']): leg for m in result.get('instances', []) for leg in m['legs']}
    active = iface.get('active') or {}
    for item in active.get('legs', []):
        leg = legs.get((item['magnet'], item['leg']))
        if leg is None:
            problems.append(dict(code='interface_unknown_leg', message='%s.%s is not drawn.' % (item['magnet'], item['leg'])))
            continue
        if item.get('min_length_um') is not None and leg['length_um'] + 1e-6 < item['min_length_um']:
            problems.append(dict(code='interface_leg_short', message='%s.%s is %.3f um, Active needs %.3f um.'
                                 % (item['magnet'], item['leg'], leg['length_um'], item['min_length_um'])))
        if item.get('min_width_um') is not None and leg['width'] + 1e-6 < item['min_width_um']:
            problems.append(dict(code='interface_leg_narrow', message='%s.%s is %.3f um wide, Active needs %.3f um.'
                                 % (item['magnet'], item['leg'], leg['width'], item['min_width_um'])))
    for point in active.get('connection_points', []):
        if point.get('min_leg_width_um') is None:
            continue
        leg = legs.get((point.get('magnet'), point.get('leg')))
        if leg is not None and leg['width'] + 1e-6 < point['min_leg_width_um']:
            problems.append(dict(code='interface_leg_narrow', message='%s needs leg %s.%s at least %.3f um wide.'
                                 % (point['name'], point['magnet'], point['leg'], point['min_leg_width_um'])))
    for item in active.get('leg_gaps', []):
        rows = [legs.get((item['magnet'], leg)) for leg in item['legs']]
        if None in rows:
            continue
        a, b = rows
        # Across the legs: the normal of leg a's final run (not always the x difference).
        line = a.get('centerline') or [a['root'], a['free_end']]
        (px, py), (qx, qy) = line[-2], line[-1]
        span = ((qx - px) ** 2 + (qy - py) ** 2) ** 0.5 or 1.0
        nx, ny = -(qy - py) / span, (qx - px) / span
        gap = abs((b['free_end'][0] - a['free_end'][0]) * nx + (b['free_end'][1] - a['free_end'][1]) * ny) - (a['width'] + b['width']) / 2
        if gap + 1e-6 < item['min_gap_um']:
            problems.append(dict(code='interface_leg_gap', message='Legs %s of %s are %.3f um apart, Active needs %.3f um.'
                                 % ('/'.join(item['legs']), item['magnet'], gap, item['min_gap_um'])))
    return problems


def _check_nport_files(nport):
    """The registered Touchstone is the file the metadata names (sha256), and its port order and
    frequencies are the solved ones."""
    import emx_adapter
    sha = nport.get('touchstone_sha256')
    if sha is not None:
        path = Path(str(nport.get('touchstone') or ''))
        if not path.is_file() or emx_adapter._hash(str(path)) != sha:
            raise ValueError('The nport Touchstone %s is not the solved file (sha256 differs or missing).' % path)
    solver = nport.get('solver') or {}
    driven = [d['pin'] for d in solver.get('definitions') or [] if d.get('driven', True)]
    if driven and [p.get('name') for p in nport.get('ports') or []] != driven:
        raise ValueError('The nport port table is not the solved port order.')
    if nport.get('frequencies_hz') is not None and solver.get('frequencies_hz') is not None and \
            [float(f) for f in nport['frequencies_hz']] != [float(f) for f in solver['frequencies_hz']]:
        raise ValueError('The nport frequencies are not the solved ones.')


def passive_section(result, nport=None, previous=None):
    """The ``passive`` section for an assembly result (and its EMX nport metadata)."""
    previous = previous or {}
    by_name = {row['name']: row for row in previous.get('magnets', [])}
    bounds = passive_top.layer_bounds(result)
    metal = passive_top.layer_metal(result)
    section = dict(owner='flux', revision=int(previous.get('revision', 0)) + 1, cell=result.get('cell'),
                   options=copy.deepcopy(result.get('options')),
                   instance='Passive_TOP', declared_areas=copy.deepcopy((previous or {}).get('declared_areas', [])),
                   magnets=[dict(name=r['name'], model=r['model'], design=r['design'], origin=r['origin'],
                                 orientation=r['orientation'], geometry_hash=r['geometry_hash'], placed_hash=r['placed_hash'],
                                 bounds=r['bounds'], coil_bounds=r.get('coil_bounds'), leg_extension=r.get('leg_extension'),
                                 layer_bounds=bounds.get(r['name']),
                                 metal=metal.get(r['name'], {}),
                                 # the drawn PGS / ring sizes of a design that leaves them blank (not hashed: the design is)
                                 **({'shield_extents': r['shield_extents']} if r.get('shield_extents') else {}),
                                 legs=[dict(leg=l['leg'], layer=l['layer'], width_um=l['width'], length_um=l['length_um'],
                                            root=l['root'], free_end=l['free_end'], centerline=l.get('centerline'))
                                       for l in r['legs']])
                            for r in result['instances']],
                   pins=[dict(name=p['name'], layer=p['layer'], bbox=p['bbox'], center=p['center'], magnet=p['instance'],
                              leg=p['leg'], from_root_um=p['from_root_um'], role=p['role'], driven=p['driven'])
                         for p in result['pins']],
                   port_order=list(result['ports']['signals']), ground_pins=list(result['ports']['grounds']),
                   assembly_hash=result['geometry_hash'], ring_hash=result.get('ring_hash'), rings=result.get('rings'),
                   points=result.get('points'),
                   em_contract=passive_top.em_contract(result['em']['signals'], result['em']['grounds'], result['em']['protocol'],
                                                       result['em'].get('return_map'), result['em']['bottom'],
                                                       passive_top.em_shared(result['em'])),
                   em_fingerprint=result.get('em_fingerprint'),
                   reference=result.get('reference'))
    if previous.get('joined'):
        section['joined'] = copy.deepcopy(previous['joined'])
    if 'em_spec' in previous:
        section['em_spec'] = copy.deepcopy(previous['em_spec'])
    for row in section['magnets']:
        prior = by_name.get(row['name'], {})
        for key in ('design_l_nh', 'role'):
            if key in prior:
                row[key] = copy.deepcopy(prior[key])
        if prior.get('structure') is not None:
            # Contract section 27 form: keep the class-level fields and restate structure / params / layers / pgs /
            # ring from the design actually assembled (only for magnets already written in that form, so former
            # files are written back exactly as before).
            import passive_registry
            for key in passive_registry.MAGNET_KEEP_FIELDS:
                if key in prior:
                    row[key] = copy.deepcopy(prior[key])
            row.update(passive_registry.magnet_fields(row['design']))
    if nport is not None:
        if nport.get('assembly_hash') != result['geometry_hash']:
            raise ValueError('The nport belongs to another assembly geometry.')
        _check_nport_files(nport)
        if nport.get('inputs_fingerprint') != result.get('em_fingerprint'):
            raise ValueError('The nport was extracted from other EM inputs (geometry, rings, connection points, ports or '
                             'reference); extract again.')
        solver = nport.get('solver')
        if (not solver or passive_top.digest(solver) != nport.get('solver_fingerprint') or
                passive_top.combined_fingerprint(nport['inputs_fingerprint'], nport['solver_fingerprint']) != nport.get('fingerprint')):
            raise ValueError('The nport metadata does not carry a consistent EMX solver record.')
        problem = solver_problem(solver, section_contract(result), selection=nport.get('numerics_selection'))
        if problem:
            raise ValueError('The nport solve does not meet the Flux EMX policy: %s.' % problem)
        section['em'] = dict(tool='EMX', fingerprint=nport['fingerprint'], inputs_fingerprint=nport['inputs_fingerprint'],
                             solver=nport['solver'], solver_fingerprint=nport['solver_fingerprint'],
                             touchstone=nport.get('touchstone'), touchstone_sha256=nport.get('touchstone_sha256'),
                             port_order=[p['name'] for p in nport['ports']], assembly_hash=nport['assembly_hash'],
                             ring_hash=None, flux_ring_hash=nport.get('ring_hash'), reference=nport.get('reference'),
                             frequencies_hz=nport.get('frequencies_hz'))
        for key in ('q_pairs', 'port_numerics', 'numerics_selection', 'companion', 'inductance_checks',
                    'raw_touchstone', 'process', 'magnet_dots'):
            if key in nport:
                section['em'][key] = copy.deepcopy(nport[key])
    elif previous.get('em'):
        section['em'] = copy.deepcopy(previous['em'])
    section['hash'] = passive_top.digest({k: v for k, v in section.items() if k not in ('revision', 'hash')})
    return section


def interface_ring_hash(iface):
    """ring_hash exactly as vco.interface.v1 defines it (section_hash of the
    top_assembly gnd_ring / vdd_ring records as written), not of Flux's rebuilt rings."""
    return vcoif.ring_hash(iface)


def flux_ring_hash(iface, options=None):
    """Flux's hash of the rings it builds from the file's present gnd_ring / vdd_ring (inputs fingerprint)."""
    errors = []
    snapped = [dict(item, **{k: passive_top._grid(item[k]) for k in ('outer', 'width') if k in item}) for item in rings(iface)]
    made = passive_top.build_rings(snapped, passive_top.HASH_GRID, errors, merged_pins=((options or {}).get('ring_pins') == 'merged'))
    return passive_top.ring_hash([item['record'] for item in made])


def _sections_complete(sections, iface):
    """Whether ``sections`` carries a hash for every active / top_assembly section the interface has."""
    if not isinstance(sections, dict):
        return False
    return all(isinstance(sections.get(key), str) and sections.get(key) for key in present_sections(iface))


# ---------------------------------------------------------------------------------------------- EM dependency
EM_DEP_VERSION = 6          # 2: keep-outs filtered by Passive metal; 3: placement / order, PGS fallbacks, rules;
#                             4: contact_strip keep-outs excluded (contract §19); 5: every Active contact structure
#                             naming connection points (kind contact / contact_strip with points / connection_point);
#                             6: by distance only -- a keep-out meeting a connection-point box is excluded when it is
#                             CONTACT_STRIP_MIN_PASSIVE_GAP_UM clear of the Passive metal (contact_strip_clearance)
CONTACT_STRIP_MIN_PASSIVE_GAP_UM = passive_top.CONTACT_STRIP_MIN_PASSIVE_GAP_UM
CONTACT_STRIP_WINDOW_FACTOR = passive_top.CONTACT_STRIP_WINDOW_FACTOR
# Labels of a keep-out, not hashed.  ``provisional`` only decides whether a marking that disagrees with the distance is
# an error (passive_top contact checks): neither the geometry nor the EM surroundings, and it changes at delivery.
EM_DEP_MARKING_FIELDS = ('kind', 'net', 'connection_point', 'points', 'provisional')
# What an EMX solve of Passive_TOP depends on (coordinator scheme b, 2026-12-01): every interface field the assembly
# reads (assembly_from_interface), except EM_DEP_EXEMPT.  The EM record of a solve stores em_dependency_hash over
# exactly these; em_status compares it (plus assembly_hash, ring_hash, the shared-ground declaration, the frozen
# hashes); whole-section hashes (interface_sections) are kept for reference only.  EM_DEP_PATHS is the machine-readable
# form (a test checks it against the paths assembly_from_interface actually reads).
# These texts are part of the hash (em_dependency ``fields``): do not reword them without a new EM_DEP_VERSION.  The last
# marking field, ``provisional``, is therefore named only in EM_DEP_MARKING_FIELDS.
EM_DEP_FIELDS = (
    'active.connection_points',
    'active.legs',
    'active.leg_gaps',
    'active.layer_rules (leg layers / leg shadow: assembly constraints)',
    'active.keepouts[] meeting the EM projection on a layer with Passive metal there (see below), except Active contact '
    'structures by distance: a keep-out meeting a connection-point box whose rest is more than '
    'CONTACT_STRIP_MIN_PASSIVE_GAP_UM from the Passive metal outside its leg window (pin box +- '
    'CONTACT_STRIP_WINDOW_FACTOR x GAP along the leg) (contract §19, '
    'contact_strip_clearance; the marking kind / points / net / connection_point plays no part)',
    'top_assembly.passive_origin',
    'top_assembly.passive_orientation',
    'top_assembly.pgs_ground',
    'top_assembly.connection_points[name == PGS_GND] (PGS_GND lead fallback)',
    'top_assembly.vss_landing.landing_strip_um (PGS_GND lead fallback)',
    'top_assembly.gnd_ring (with segments / openings / gaps)',
    'top_assembly.vdd_ring (with segments / openings / gaps)',
    'passive.magnets[] in order: name, origin, orientation, design',
    'passive.options (shared_ground_conductors included)',
    'passive.declared_areas',
)
EM_DEP_PATHS = ('active.pin_mode', 'active.leg_branches', 'active.connection_points', 'active.legs', 'active.leg_gaps', 'active.layer_rules', 'active.keepouts',
                'top_assembly.passive_origin', 'top_assembly.passive_orientation', 'top_assembly.pgs_ground',
                'top_assembly.connection_points', 'top_assembly.vss_landing', 'top_assembly.gnd_ring',
                'top_assembly.vdd_ring', 'passive.magnets', 'passive.options', 'passive.declared_areas',
                'passive.joined')
# Read by the assembly but no EM input: the format tag, the Passive_TOP cell name and the owner tag (owner only marks keep-outs
# provisional, which is not hashed either: EM_DEP_MARKING_FIELDS).
EM_DEP_EXEMPT = ('schema', 'passive.cell', 'passive.owner')
# Read by value, never hashed as a block: the top-level ``layer_rules`` (the layout generator's roles of the PDK; no
# hashed section).  Its values reach the EM record through the existing paths: em_dep_keepout_margin_um becomes the
# dependency's keepout_margin_um (and selects the keep-outs), uses.leg_layers / leg_keepout_below the assembly
# constraints (assembly_inputs_hash), uses.ground_route the PGS_GND lead default layer (assembly geometry).  Its
# pdk / roles_file / roles_sha256 / drc_overrides play no part.  A block equal to the built-in values hashes the
# same as no block.
EM_DEP_BY_VALUE = ('layer_rules',)
# EM projection: per magnet the bounding box of its bounds and its legs (root -> free end, +- half the leg width), in
# the TOP frame (top_assembly passive placement), grown by the keep-out layer's margin below.  A keep-out counts only
# when its bbox meets a grown projection AND the grown box of that magnet's real metal on the keep-out's own layer
# (passive_top.layer_bounds: polygons + via enclosures; written as passive.magnets[].layer_bounds), or a grown ring
# strip on its layer (top_assembly gnd_ring / vdd_ring segments, else the frame of outer / width).  So an Active
# keep-out on M3 under a leg with no Passive M3 there does not count; M1 under a coil with a PGS does.  Touching
# counts.  A passive section without layer_bounds (older Flux) uses the projection for every layer.
# The margin covers the largest (wide-metal)
# spacing of the layer: the installation's own table (edition_data), else EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM.  The
# margins are hashed with the dependency, so a change of these constants makes every older record stale.
# An interface with a top-level ``layer_rules`` block takes its ``em_dep_keepout_margin_um`` instead (the PDK's roles
# file; missing layers take its ``default``, else EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM): keepout_margin_um(iface).  A
# table equal to the built-in one leaves the dependency and its hash unchanged.
EM_DEP_KEEPOUT_MARGIN_UM = dict(edition_data.get('em_dep_keepout_margin_um') or {})
EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM = 2.0


def keepout_margin_um(iface):
    """``(table, default)`` of the EM keep-out margin for ``iface``: its top-level ``layer_rules``
    ``em_dep_keepout_margin_um`` when it has one, else EM_DEP_KEEPOUT_MARGIN_UM / EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM."""
    return layer_roles.keepout_margins((iface or {}).get('layer_rules'), EM_DEP_KEEPOUT_MARGIN_UM,
                                       EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM)


def _top_box(frame, box):
    top = frame.box(box)
    return [[min(top[0][0], top[1][0]), min(top[0][1], top[1][1])], [max(top[0][0], top[1][0]), max(top[0][1], top[1][1])]]


def _em_regions(iface, assembly=None):
    """EM projection regions (TOP frame, before the margin): per magnet ``(projection box, {layer: metal box})`` --
    the projection is the bounding box of the magnet's bounds and legs (root -> free end, +- half the leg width); the
    layer boxes bound its real metal per conductor layer (assembly geometry, else the passive section's
    ``magnets[].layer_bounds``; a record without them falls back to the projection for every layer) -- and the rings'
    strips per layer."""
    frame = _frame(iface)
    regions = []
    if assembly:
        per_layer = passive_top.layer_bounds(assembly)
        magnets = [dict(m, layer_bounds=per_layer.get(m['name'])) for m in assembly.get('instances') or []]
    else:
        magnets = (iface.get(PASSIVE) or {}).get('magnets') or []
    for magnet in magnets:
        points = []
        bounds = magnet.get('bounds')
        if bounds:
            points += [list(bounds[0]), list(bounds[1])]
        for leg in magnet.get('legs') or []:
            try:
                half = float(leg.get('width', leg.get('width_um')) or 0.0) / 2.0
            except (TypeError, ValueError):
                half = 0.0
            for end in (leg.get('root'), leg.get('free_end')):
                # only coordinates: a flag such as ``root: true`` (temporary passive sections) is no point
                if isinstance(end, (list, tuple)) and len(end) == 2 and all(
                        isinstance(v, (int, float)) and not isinstance(v, bool) for v in end):
                    points += [[end[0] - half, end[1] - half], [end[0] + half, end[1] + half]]
        if not points:
            continue
        box = _top_box(frame, [[min(p[0] for p in points), min(p[1] for p in points)], [max(p[0] for p in points), max(p[1] for p in points)]])
        layers = magnet.get('layer_bounds')
        regions.append((box, None if layers is None else {k: _top_box(frame, v) for k, v in layers.items()}))
    # The rings as the assembly draws them (passive_top.build_rings: segments, openings[].cut and former gaps cut
    # out), per layer, mapped back to the TOP frame.
    errors = []
    try:
        made = passive_top.build_rings(rings(iface), passive_top.HASH_GRID, errors)
    except Exception:                       # malformed rings: no ring regions (the ring itself is in the hash)
        made = []
    for ring_ in made:
        for poly in ring_['polygons']:
            xs, ys = [p[0] for p in poly['points']], [p[1] for p in poly['points']]
            strip = _top_box(frame, [[min(xs), min(ys)], [max(xs), max(ys)]])
            regions.append((strip, {poly['layer']: strip}))
    return regions


def _nm_box(box):
    """[[x0, y0], [x1, y1]] with sorted corners (as the assembly normalises rectangles) in integer nm."""
    (ax, ay), (bx, by) = box
    return [int(round(min(ax, bx) * 1000)), int(round(min(ay, by) * 1000)), int(round(max(ax, bx) * 1000)),
            int(round(max(ay, by) * 1000))]


def _meets(box, other, margin):
    """Closed intersection on the integer nm grid, ``other`` grown by ``margin`` um (touching counts)."""
    x0, y0, x1, y1 = _nm_box(box)
    bx0, by0, bx1, by1 = _nm_box(other)
    m = int(round(margin * 1000))
    return x0 <= bx1 + m and bx0 - m <= x1 and y0 <= by1 + m and by0 - m <= y1


def _em_keepouts(iface, regions, assembly=None):
    """Keep-outs of the EM dependency: meeting a magnet's projection AND the (grown) box of that magnet's Passive metal
    on the keep-out's own layer (a layer without Passive metal there does not count), or a ring strip on its layer;
    never an Active contact structure by distance (contact_strip_clearance)."""
    chosen = []
    cache = {}
    margins, margin_default = keepout_margin_um(iface)
    for item in (iface.get('active') or {}).get('keepouts') or []:
        if contact_strip_clearance(iface, item, assembly, _cache=cache)['excluded']:
            continue        # contract §19: an Active contact structure by distance; EM sees its connection point only
        try:
            box = _box2(item['bbox'])
            _nm_box(box)
        except (KeyError, TypeError, ValueError, IndexError):
            chosen.append(item)                     # malformed: kept, so any change of it counts
            continue
        layer = item.get('layer')
        margin = margins.get(layer, margin_default)
        for projection, layers in regions:
            if not _meets(box, projection, margin):
                continue
            metal = projection if layers is None else layers.get(layer)
            if metal is not None and _meets(box, metal, margin):
                chosen.append(item)
                break
    # The marking (EM_DEP_MARKING_FIELDS) plays no part: only the geometry and the name are hashed.
    chosen = [{k: v for k, v in item.items() if k not in EM_DEP_MARKING_FIELDS} if isinstance(item, dict) else item
              for item in chosen]
    return sorted(chosen, key=lambda k: json.dumps(passive_top.canonical(k), sort_keys=True))


def leg_paths(iface):
    """The redrawn legs' centre lines from the interface (``active.legs`` path_um, or x_span_um / root_box /
    farthest_point_y_um), Passive_TOP frame: ``{(magnet, leg): [[x, y], ...]}``; legs Flux keeps as generated are absent."""
    iface = standard_legs(iface)
    out = {}
    for magnet in {item.get('magnet') for item in (iface.get('active') or {}).get('legs') or [] if isinstance(item, dict)}:
        try:
            specs = leg_overrides(iface, magnet) or {}
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        for leg, spec in specs.items():
            if spec.get('path'):
                out[(magnet, leg)] = [[round(float(x), 9), round(float(y), 9)] for x, y in spec['path']]
    return out


def _passive_metal(iface, assembly=None, cache=None):
    """Passive metal per layer (Passive_TOP frame, rings included) and leg centre lines ``{(magnet, leg): (line, width)}``,
    from the assembly result, else from the passive section (``magnets[].metal`` / ``legs[].centerline``); metal None
    when the section does not carry it."""
    if cache is not None and 'metal' in cache:
        return cache['metal'], cache['legs']
    metal, legs = {}, {}
    if assembly:
        for poly in (assembly.get('geometry') or {}).get('polygons', []):
            metal.setdefault(poly['layer'], []).append(poly['points'])
        import magconn
        for via in (assembly.get('geometry') or {}).get('vias', []):
            for side in ('lower', 'upper'):
                metal.setdefault(via[side], []).append(passive_top._rect_points(magconn.via_box(via, side)))
        for r in assembly.get('instances') or []:
            for l in r.get('legs') or []:
                if l.get('centerline'):
                    legs[(r['name'], l['leg'])] = (l['centerline'], float(l['width']))
    else:
        magnets = (iface.get(PASSIVE) or {}).get('magnets') or []
        if not magnets or any(m.get('metal') is None for m in magnets):
            metal = None
        else:
            for m in magnets:
                for layer, polys in m['metal'].items():
                    metal.setdefault(layer, []).extend(polys)
        paths = leg_paths(iface)
        for m in magnets:
            for l in m.get('legs') or []:
                line = l.get('centerline') or paths.get((m['name'], l['leg']))
                if not line and all(isinstance(e, (list, tuple)) and len(e) == 2 and all(
                        isinstance(v, (int, float)) and not isinstance(v, bool) for v in e) for e in (l.get('root'), l.get('free_end'))):
                    line = [l['root'], l['free_end']]
                try:
                    width = float(l.get('width_um', l.get('width')))
                except (TypeError, ValueError):
                    width = None
                if line and width:
                    legs[(m['name'], l['leg'])] = (line, width)
    if metal is not None:
        try:
            for ring_ in passive_top.build_rings(rings(iface), passive_top.HASH_GRID, []):
                for poly in ring_['polygons']:
                    metal.setdefault(poly['layer'], []).append(poly['points'])
        except Exception:                   # noqa: BLE001 - malformed rings: no ring metal (the rings are hashed)
            pass
    if cache is not None:
        cache['metal'], cache['legs'] = metal, legs
    return metal, legs


def contact_strip_clearance(iface, keepout, assembly=None, _cache=None):
    """Contract §19 classification of one keep-out (public: the layout generator calls the same function).

    A keep-out that shares area with connection-point boxes (``active.connection_points[].bbox`` / ``rects`` on its
    layer) is measured: from the keep-out minus those boxes to all Passive metal of the layer (own leg, other leg,
    leads, coil, other magnets, rings) minus, per box, the exemption window on its leg (the box extended by
    CONTACT_STRIP_WINDOW_FACTOR x CONTACT_STRIP_MIN_PASSIVE_GAP_UM along the leg's centre line on both ends, full leg
    width).  Excluded from the EM dependency when that distance is strictly greater than
    CONTACT_STRIP_MIN_PASSIVE_GAP_UM on the integer nm grid (also when nothing is left of it).  Without Passive metal (an older passive section) the keep-out is not excluded.  Returns
    ``{candidate, connection_points, clearance_um, excluded, limit_um, reason}``."""
    iface = standard_legs(iface)
    out = dict(candidate=False, connection_points=[], clearance_um=None, excluded=False,
               limit_um=CONTACT_STRIP_MIN_PASSIVE_GAP_UM, reason='')
    try:
        frame = _frame(iface)
        box = _inverse_box(frame, keepout['bbox'])
    except (KeyError, TypeError, ValueError, IndexError):
        out['reason'] = 'malformed keep-out'
        return out
    rect = passive_top._rect_points(box)
    layer = keepout.get('layer')
    hits = []
    for cp in (iface.get('active') or {}).get('connection_points') or []:
        if not isinstance(cp, dict) or cp.get('layer') not in (None, layer):
            continue
        rects = cp.get('contact_rects') or cp.get('rects') or ([cp['bbox']] if cp.get('bbox') else [])
        for r in rects:
            try:
                cbox = passive_top._rect_points(_inverse_box(frame, r))
            except (TypeError, ValueError, IndexError):
                continue
            if passive_top.shared_area(cbox, rect) > passive_top.AREA_EPS:
                hits.append((cp, cbox))
    if not hits:
        # not a contact structure (no connection point): counted by the projection rule; the distance is information
        metal, _legs = _passive_metal(iface, assembly, _cache)
        if metal is not None:
            gap = passive_top.contact_clearance(rect, [], metal.get(layer, []), [])
            out['clearance_um'] = None if gap in (None, float('inf')) else round(gap, 6)
        out['reason'] = 'meets no connection-point box (not a contact structure)'
        return out
    out.update(candidate=True, connection_points=sorted({cp.get('name') for cp, _b in hits}))
    metal, legs = _passive_metal(iface, assembly, _cache)
    if metal is None:
        out['reason'] = 'no Passive metal in the passive section (older Flux): not excluded'
        return out
    windows = []
    for cp, cbox in hits:
        line = legs.get((cp.get('magnet'), cp.get('leg')))
        windows += passive_top.leg_window(line[0], line[1], cbox) if line else [cbox]
    gap = passive_top.contact_clearance(rect, [b for _cp, b in hits], metal.get(layer, []), windows)
    out['clearance_um'] = None if gap is None else (round(gap, 6) if gap != float('inf') else None)
    out['excluded'] = passive_top.clearance_excludes(gap if gap != float('inf') else None)
    out['reason'] = ('nothing left beside its connection point(s)' if gap is None else
                     'no Passive metal within reach' if gap == float('inf') else
                     '%.3f um %s %.3f um' % (gap, '>' if out['excluded'] else '<=', CONTACT_STRIP_MIN_PASSIVE_GAP_UM))
    return out


def em_dependency(iface, assembly=None):
    """The EM dependency of ``iface`` (EM_DEP_FIELDS), canonical.  ``assembly``: the Flux assembly result the solve
    used (magnets with placement and order, options, projection); without it the passive section supplies them."""
    iface = standard_legs(iface)
    active = iface.get('active') or {}
    top = iface.get('top_assembly') or {}
    passive = iface.get(PASSIVE) or {}
    if assembly:
        magnets = [dict(name=r['name'], origin=r.get('origin'), orientation=r.get('orientation'),
                        design=_legacy_canonical(r.get('design')))
                   for r in assembly.get('instances') or []]
        options = assembly.get('options')
    else:
        # Contract section 27: the design of a new-form magnet is the one its structure / params resolve to, so a
        # magnet written in either form with the same geometry has the same dependency (targets, ports, class are
        # no EM input).
        magnets = [dict(name=m['name'], origin=m.get('origin'), orientation=m.get('orientation'), design=_dep_design(m))
                   for m in passive.get('magnets') or []]
        options = passive.get('options')
    pgs_points = [p for p in top.get('connection_points') or [] if isinstance(p, dict) and p.get('name') == 'PGS_GND']
    active_mode = active.get('pin_mode')
    pin_mode = {'pin_mode': active_mode} if active_mode not in (None, 'legacy') else {}
    side = leg_branches.rows(active.get('leg_branches'))
    if side:
        pin_mode['leg_branches'] = side
    joined = {'joined': passive_join.groups(passive['joined'])} if passive.get('joined') else {}
    fields = [*EM_DEP_FIELDS, *('active.' + key for key in pin_mode), *('passive.' + key for key in joined)]
    margins, margin_default = keepout_margin_um(iface)
    return dict(version=EM_DEP_VERSION, fields=fields,
                keepout_margin_um=dict(margins, default=margin_default),
                contact_strip_min_passive_gap_um=CONTACT_STRIP_MIN_PASSIVE_GAP_UM,
                contact_strip_window_factor=CONTACT_STRIP_WINDOW_FACTOR,
                active=dict(connection_points=active.get('connection_points'), legs=active.get('legs'),
                            leg_gaps=active.get('leg_gaps'), layer_rules=active.get('layer_rules'),
                            keepouts=_em_keepouts(iface, _em_regions(iface, assembly), assembly), **pin_mode),
                top_assembly=dict({k: top.get(k) for k in ('passive_origin', 'passive_orientation', 'pgs_ground', 'gnd_ring',
                                                            'vdd_ring')},
                                  pgs_gnd_points=pgs_points,
                                  vss_landing_strip_um=(top.get('vss_landing') or {}).get('landing_strip_um')),
                passive=dict(magnets=magnets, options=options, declared_areas=passive.get('declared_areas') or [], **joined))


def _legacy_canonical(design):
    """The EM-dependency form of a normalized design: fields added to a structure later (hook
    ``em_dep_legacy_defaults``: {name: value}) are dropped while they all hold their defaults, so the design hashes
    exactly as before they existed (em_dep v6, contract 27.7).  Any other design is returned unchanged."""
    model = design.get('model') if isinstance(design, dict) else None
    defaults = structure_rules.hook(model, 'em_dep_legacy_defaults')
    if not defaults:
        return design
    params = design.get('parameters')
    if not isinstance(params, dict) or not all(params.get(k) == v for k, v in defaults.items()):
        return design
    return dict(design, parameters={k: v for k, v in params.items() if k not in defaults})


def _dep_design(magnet):
    if magnet.get('structure') is None:
        # former form: exactly as before (em_dep v6 bit for bit; a design written back from a result carries the later
        # defaults, hashed without them as the assembly path does)
        return _legacy_canonical(magnet.get('design'))
    try:
        return _legacy_canonical(magnet_design(magnet))
    except ValueError:
        return magnet.get('design')                     # malformed new form: hashed as written


def em_dependency_hash(iface, assembly=None):
    """vco.interface.v1 section_hash rules (every float on the 0.005 grid, ints kept, sort_keys, compact) over
    :func:`em_dependency`."""
    return passive_top.digest(em_dependency(iface, assembly))


def em_dependency_source(iface):
    """The interface parts an assembly carries so that its result can hash its EM dependency (of the passive section
    only the declared areas; magnets and options come from the result)."""
    out = {k: copy.deepcopy(iface.get(k)) for k in ('schema', 'active', 'top_assembly')}
    out[PASSIVE] = dict(declared_areas=copy.deepcopy((iface.get(PASSIVE) or {}).get('declared_areas')))
    if (iface.get(PASSIVE) or {}).get('joined'):
        out[PASSIVE]['joined'] = copy.deepcopy(iface[PASSIVE]['joined'])
    if iface.get('layer_rules') is not None:     # the PDK's keep-out margins (EM_DEP_BY_VALUE); absent: as before
        out['layer_rules'] = copy.deepcopy(iface['layer_rules'])
    return out


def present_sections(iface):
    """Section hashes of the present active / top_assembly (vco.interface.v1 section_hash)."""
    return {key: passive_top.digest(iface[key]) for key in ('active', 'top_assembly') if isinstance(iface.get(key), dict)}


def present_inputs_hash(iface, result):
    """assembly_inputs_hash of the assembly this file gives today, with the result's own magnet designs and options."""
    designs = {r['name']: r['design'] for r in result.get('instances') or []}
    options = {k: v for k, v in (result.get('options') or {}).items()}
    try:
        asm = assembly_from_interface(iface, designs=designs or None, options=options)
    except (ValueError, KeyError, TypeError):
        return None
    return passive_top.assembly_inputs_hash(asm)


def section_contract(result):
    em = result['em']
    return passive_top.em_contract(em['signals'], em['grounds'], em['protocol'], em.get('return_map'), em['bottom'],
                                   passive_top.em_shared(em))


def _trusted_nonuniform(selection, frequencies):
    selection = selection or {}
    tier = selection.get('selected')
    if not frequencies or not tier or selection.get('quick') or selection.get('status') != 'trusted':
        return False
    for attempt in selection.get('attempts') or []:
        if attempt.get('tier') == tier and attempt.get('status') == 'trusted':
            return all(settings.get('uniform_sources') is False and settings.get('frequencies_hz') == frequencies
                       for settings in (attempt.get(role, {}).get('settings') or {} for role in ('main', 'companion')))
    return False


def solver_problem(solver, contract, expected=None, *, selection=None):
    """Check bottom contact flags and source policy, plus any pinned solver metadata.

    Internal ports default to uniform sources. An explicitly nonuniform full-grid solve may be
    published after both the main and companion networks pass trust checks on that grid.
    """
    argv = solver.get('argv') or []
    for name in contract.get('bottom') or []:
        if '--bottom=' + name not in argv:
            return 'bottom contact of %s missing from the command line' % name
    if (contract.get('bottom') and '--uniform-sources' not in argv
            and not _trusted_nonuniform(selection, solver.get('frequencies_hz'))):
        return '--uniform-sources missing with internal ports'
    if any(a.startswith('--bottom=') and a[9:] not in (contract.get('bottom') or []) for a in argv):
        return 'a --bottom option the port contract does not declare'
    for key, value in (expected or {}).items():
        if solver.get(key) != value:
            return '%s differs from the expected solver' % key
    return None


def write_passive(iface, result, nport=None):
    """A copy of ``iface`` whose ``passive`` section describes ``result``; nothing else changes."""
    _check(iface)
    if not result.get('ok'):
        raise ValueError('Only a valid assembly can be written to the interface.')
    if result.get('options', {}).get('contract') and result.get('points') != current_points(iface):
        raise ValueError('The assembly was not built from the connection points of this interface file.')
    before = {key: copy.deepcopy(iface.get(key)) for key in iface if key != PASSIVE}
    out = copy.deepcopy(iface)
    out[PASSIVE] = passive_section(result, nport, iface.get(PASSIVE))
    ring = interface_ring_hash(iface)
    # The rings this result was built from must be the file's present rings; only then may a new EM result carry
    # the present interface ring hash.  A stored EM result keeps the hashes of its own solve: it is never
    # refreshed by a write-back, so a ring change leaves it stale for Flux and for config_post alike.
    same_rings = result.get('ring_hash') == flux_ring_hash(iface, result.get('options'))
    if nport is not None and not same_rings:
        raise ValueError('The assembly was built from other rings than this interface file; assemble and extract again.')
    present = present_inputs_hash(iface, result)
    dep_match = bool(nport is not None and nport.get('em_dep_hash') and result.get('em_dep_hash') == nport['em_dep_hash']
                     and em_dependency_hash(iface, result) == nport['em_dep_hash'])
    if nport is not None and nport.get('em_dep_hash') and not dep_match:
        raise ValueError('The EM dependency of this interface file is not the one of the solve (connection points, legs, '
                         'keep-outs at the Passive body, rings, PGS_GND, placement or designs differ); assemble and extract '
                         'again.')
    if nport is not None and not dep_match and present != result.get('assembly_inputs_hash'):
        # Connection points, legs, keep-outs, PGS_GND pins (pgs_ground), rings ... of this file differ from
        # the ones the assembly (and its nport) was built from.
        raise ValueError('The assembly was not built from this interface file (connection points, legs, PGS_GND pins, rings '
                         'or constraints differ); assemble and extract again.')
    out[PASSIVE]['ring_hash'] = ring
    if nport is not None:
        out[PASSIVE]['em']['ring_hash'] = ring
        out[PASSIVE]['em']['assembly_inputs_hash'] = present
        # The interface sections of the solve: from the nport (recorded when EMX ran), never from this write-back.
        out[PASSIVE]['em']['interface_sections'] = copy.deepcopy(nport.get('interface_sections'))
        if nport.get('em_dep_hash'):
            out[PASSIVE]['em']['em_dep_hash'] = nport['em_dep_hash']
            out[PASSIVE]['em']['em_dep_version'] = EM_DEP_VERSION
        if not dep_match and not _sections_complete(nport.get('interface_sections'), iface):
            # Legacy metadata without the section hashes of its solve cannot prove which Active /
            # top_assembly (legs, leg_gaps, keep-outs ...) it was solved for: stale for every reader.
            em = out[PASSIVE]['em']
            em.update(assembly_hash='invalidated', ring_hash='invalidated',
                      invalidated=dict(reason='nport metadata without interface_sections (legacy); extract again',
                                       former_assembly_hash=em.get('assembly_hash'), former_ring_hash=ring))
    elif out[PASSIVE].get('em') and out[PASSIVE]['em'].get('em_dep_hash') and \
            out[PASSIVE]['em'].get('assembly_hash') != 'invalidated':
        # EM dependency record (scheme b): another assembly or another EM dependency invalidates it; a change outside
        # the dependency (decap, hcells, keep-outs off the projection) does not.
        em = out[PASSIVE]['em']
        if em.get('assembly_hash') != result['geometry_hash'] or em['em_dep_hash'] != em_dependency_hash(out):
            em.update(assembly_hash='invalidated', ring_hash='invalidated',
                      invalidated=dict(reason='passive section rewritten for another assembly / EM dependency without a new '
                                       'EM solve', former_assembly_hash=em.get('assembly_hash'), former_ring_hash=em.get('ring_hash')))
    elif out[PASSIVE].get('em') and out[PASSIVE]['em'].get('assembly_hash') != 'invalidated' and \
            not _sections_complete(out[PASSIVE]['em'].get('interface_sections'), iface):
        # A stored EM record without the complete section hashes of its solve (legacy, or only some
        # sections) cannot be shown current by anyone; a write-back without an nport invalidates it.
        em = out[PASSIVE]['em']
        em.update(assembly_hash='invalidated', ring_hash='invalidated',
                  invalidated=dict(reason='stored EM record without complete interface_sections (legacy); extract again',
                                   former_assembly_hash=em.get('assembly_hash'), former_ring_hash=em.get('ring_hash')))
    elif out[PASSIVE].get('em') and (out[PASSIVE]['em'].get('assembly_hash') != result['geometry_hash'] or
                                     out[PASSIVE]['em'].get('assembly_inputs_hash') != present):
        # A passive section for another assembly invalidates the stored EM result for every reader.
        em = out[PASSIVE]['em']
        em.update(assembly_hash='invalidated', ring_hash='invalidated',
                  invalidated=dict(reason='passive section rewritten for another assembly without a new EM solve',
                                   former_assembly_hash=em.get('assembly_hash'), former_ring_hash=em.get('ring_hash')))
    out[PASSIVE]['hash'] = passive_top.digest({k: v for k, v in out[PASSIVE].items() if k not in ('revision', 'hash')})
    after = {key: out.get(key) for key in out if key != PASSIVE}
    if before != after:
        raise RuntimeError('Flux may write only the passive section.')
    return out


def _winding_fields(magnet, kind, parameters, targets):
    """Winding roles of a magnet with their turn parameters.  Its class decides, not its parameter names: a pack
    inductor may have primary_turns as well.  Design values for other roles are refused."""
    if kind not in ('inductor', 'transformer'):
        kind = 'transformer' if 'primary_turns' in parameters else 'inductor'
    fields = {'inductor': 'turns'} if kind == 'inductor' else {'primary': 'primary_turns', 'secondary': 'secondary_turns'}
    unknown = set(targets) - set(fields)
    if unknown:
        raise ValueError('%s: unknown design_l_nh winding roles %s.' % (magnet, sorted(unknown)))
    return fields


def inductance_checks(iface, result, nport, f0_hz):
    """Compare differential open-circuit L_eff at f0 with each winding's declared design L."""
    import nport_checks

    passive = iface.get(PASSIVE) or {}
    design_targets = {row['name']: row.get('design_l_nh') or {} for row in passive.get('magnets', [])}
    classes = {row['name']: row.get('class') or row.get('role') for row in passive.get('magnets', [])}
    pairs = {(row['magnet'], row['winding']): row['pair'] for row in nport['q_pairs']}
    _, names, _, net = nport_checks.load(nport['companion']['directory'])
    checks = []
    for instance in result['instances']:
        magnet = instance['name']
        parameters = instance['design']['parameters']
        targets = design_targets.get(magnet, {})
        if not isinstance(targets, dict):
            raise ValueError('%s.design_l_nh must map winding roles to values.' % magnet)
        turn_fields = _winding_fields(magnet, classes.get(magnet), parameters, targets)
        for winding, turn_field in turn_fields.items():
            pair = pairs.get((magnet, winding))
            target = targets.get(winding)
            row = dict(magnet=magnet, winding=winding, pair=pair, f0_hz=f0_hz, design_l_nh=target, tolerance=0.10)
            if pair is None:
                row['status'] = 'missing_pair'
            else:
                values, _, _ = nport_checks.direct_q(net, names, pair, [], [f0_hz / passive_top.G])
                measured = values.get(round(f0_hz / passive_top.G, 4), {}).get('L_nH')
                row['l_eff_nh'] = measured
                if measured is None or not math.isfinite(measured) or measured <= 0:
                    row['status'] = 'unavailable'
                elif target is None:
                    row['status'] = 'missing_target'
                else:
                    deviation = measured / target - 1
                    row.update(relative_error=deviation, status='pass' if abs(deviation) <= 0.10 + 1e-12 else 'out_of_tolerance')
                    if row['status'] != 'pass':
                        scale = target / measured
                        row['suggestion'] = dict(parameter='inner_diameter', current_um=parameters['inner_diameter'],
                                                 estimate_um=round(parameters['inner_diameter'] * scale, 3),
                                                 basis='First-order L proportional to diameter or turns squared. Recheck geometry and EM.')
                        if turn_field in parameters:
                            row['suggestion'].update(turn_parameter=turn_field, turn_estimate=round(parameters[turn_field] * math.sqrt(scale), 3))
            checks.append(row)
    return checks


# The halves of a tapped inductor are measured to the end of the shared TAP lead, whose inductance counts as negative
# coupling.  One continuous winding with loosely coupled halves then reads slightly below zero; only a value below this
# means halves wound against each other (both dotted at CT, as in a head transformer).
OPPOSED_HALVES_K = -0.2


def magnet_dots(nport, f0_hz):
    """Dotted terminals of every magnet with two coupled windings, from the sign of the solved mutual inductance.

    Written like the design's ``split.magnet_dots``: ``k`` > 0 and two ``windings`` of ``dot`` / ``end`` (P1 P2 and S1 S2
    of a transformer, the halves P CT and CT N of a tapped inductor) with their nets (pin name before ``__``); currents
    into the dotted terminals add their flux.  ``pins`` are the solved pins, ``f_hz`` the solved frequency nearest to
    f0.  Halves of a tapped inductor also carry ``k_measured``, which includes the shared TAP lead (it may be slightly
    negative for a plain winding, OPPOSED_HALVES_K); their ``k`` is its size.  A magnet without a usable value carries ``error`` instead of ``k`` and ``windings``."""
    windings = {}
    for row in nport.get('q_pairs') or []:
        windings.setdefault(row['magnet'], {})[row['winding']] = row
    out = []
    for magnet, rows in sorted(windings.items()):
        if 'primary' in rows and 'secondary' in rows:
            ends = [('P1', 'P2') + tuple(rows['primary']['pair']), ('S1', 'S2') + tuple(rows['secondary']['pair'])]
        elif 'inductor' in rows and rows['inductor'].get('ground'):
            positive, negative = rows['inductor']['pair']
            tap = rows['inductor']['ground'][0]
            ends = [('P', 'CT', positive, tap), ('CT', 'N', tap, negative)]
        else:
            continue
        pairs = [end[2:] for end in ends]
        try:
            metrics = passive_top.pair_metrics(nport['touchstone'], nport, pairs, [tuple(pairs)])
            key = 'k[%s]' % ','.join(pairs[0] + pairs[1])
            usable = [f for f, v in metrics.items() if f > 0 and v.get(key) is not None and math.isfinite(v[key])]
            if not usable:
                raise ValueError('no frequency with a coupling value')
            frequency = min(usable, key=lambda f: abs(f - f0_hz))
            k = metrics[frequency][key]
            if not k:
                raise ValueError('the coupling is zero')
        except (KeyError, OSError, ValueError) as exc:
            out.append(dict(magnet=magnet, error=str(exc)))
            continue
        halves = ends[0][1] == 'CT'
        if k < (OPPOSED_HALVES_K if halves else 0):
            ends[1] = (ends[1][1], ends[1][0], ends[1][3], ends[1][2])
        out.append(dict(magnet=magnet, k=abs(k), **({'k_measured': k} if halves else {}), f_hz=frequency, windings=[
            dict(dot=dot, end=end, dot_net=first.split('__')[0], end_net=second.split('__')[0], pins=[first, second])
            for dot, end, first, second in ends]))
    return out


def extract_emx(iface, result, passive, em_cell, source_context, run_dir, overrides=None, em_spec=None, spectre=True, quick=False, before_solve=None):
    """Run automatic EMX and publish interface.flux.json after a trusted solve.

    For pre-A1 inputs supply em_spec explicitly when the interface has no
    passive.em_spec. The caller supplies the native library context and holds
    any workspace/resource locks around the extraction.
    """
    _check(iface)
    if not result.get('ok') or result.get('conflicts'):
        raise ValueError('The Passive_TOP assembly must be valid and free of placement conflicts.')
    problems = check_constraints(iface, result)
    if problems:
        raise ValueError('Passive_TOP interface constraints failed: %s.' % problems)
    if result.get('em_dep_hash') != em_dependency_hash(iface, result) or result.get('points') != current_points(iface):
        raise ValueError('The Passive_TOP assembly does not match this interface.')
    if present_inputs_hash(iface, result) != result.get('assembly_inputs_hash'):
        raise ValueError('The Passive_TOP assembly does not match the placement or constraints in this interface.')
    previous = iface.get(PASSIVE) or {}
    spec = em_spec if em_spec is not None else previous.get('em_spec') or {}
    keys = ('f_min_hz', 'f0_hz', 'f_max_hz')
    if any(isinstance(spec.get(k), bool) or not isinstance(spec.get(k), (int, float)) for k in keys):
        raise ValueError('An EM specification needs numeric f_min_hz, f0_hz and f_max_hz.')
    for magnet in previous.get('magnets', []):
        targets = magnet.get('design_l_nh', {})
        if not isinstance(targets, dict) or any(isinstance(v, bool) or not isinstance(v, (int, float))
                                               or not math.isfinite(v) or v <= 0 for v in targets.values()):
            raise ValueError('%s.design_l_nh must map winding roles to positive finite nH values.' % magnet['name'])
    design = {row['name']: row['design']['parameters'] for row in result.get('instances', ())}
    for magnet in previous.get('magnets', []):          # before the solve, not after it
        if magnet['name'] in design:
            _winding_fields(magnet['name'], magnet.get('class') or magnet.get('role'), design[magnet['name']],
                            magnet.get('design_l_nh') or {})
    lo, f0, hi = (spec[k] for k in keys)
    reclassification = False
    if str(previous.get('owner', '')).split(' ', 1)[0] == 'layout-gen':
        cache = {}
        for item in (iface.get('active') or {}).get('keepouts', ()):
            if item.get('kind') != 'contact_strip':
                continue
            clearance = contact_strip_clearance(iface, item, result, _cache=cache)
            if clearance['clearance_um'] is not None and clearance['clearance_um'] <= clearance['limit_um']:
                reclassification = True
                break
    nport, receipt = passive_top.solve_emx(
        passive, em_cell, result, source_context, run_dir, (lo, hi), f0, overrides, spectre=spectre,
        harmonics=spec.get('harmonics', 7), keepout_reclassification_required=reclassification,
        measure_inductance=lambda meta: inductance_checks(iface, result, meta, f0),
        quick=quick, before_solve=before_solve)
    if nport is None:
        return receipt
    directory = Path(run_dir).resolve()
    nport['inductance_checks'] = receipt['attempts'][-1]['inductance_checks']
    nport['magnet_dots'] = magnet_dots(nport, f0)
    source = dict(iface, passive=dict(previous, em_spec=copy.deepcopy(spec)))
    written = write_passive(source, result, nport)
    passive_top._write_json(directory / receipt['selected'] / 'nport.json', nport)
    passive_top._write_json(directory / 'nport.json', nport)
    passive_top._write_json(directory / 'interface.flux.json', written)
    return dict(receipt, inductance_checks=nport['inductance_checks'],
                interface=str(directory / 'interface.flux.json'))


def current_points(iface):
    """The interface's connection points in the canonical fingerprint form (Passive_TOP frame)."""
    rows = []
    for magnet, legs in read_connection_points(iface).items():
        for leg, pins in legs.items():
            for pin in pins:
                rows.append(dict(name=pin['name'], magnet=magnet, leg=leg, at=[float(v) for v in pin['at_top']],
                                 layer=pin.get('layer'), contact=pin.get('contact'), length=float(pin['length']),
                                 bbox=pin.get('bbox_top')))
    return sorted(rows, key=lambda row: (row['name'], json.dumps(row.get('bbox'))))


def em_hints(iface):
    """Information next to em_status: which whole sections changed since the solve (not a stale reason when the
    record has em_dep_hash)."""
    em = ((iface.get(PASSIVE) or {}).get('em')) or {}
    stored = em.get('interface_sections') or {}
    present = present_sections(iface)
    changed = sorted(k for k in present if stored.get(k) != present[k])
    hints = ['section %s changed since the EM solve (outside the EM dependency)' % k for k in changed] \
        if em.get('em_dep_hash') and em.get('em_dep_hash') == em_dependency_hash(iface) else []
    return dict(changed_sections=changed, hints=hints, em_dep_hash=em.get('em_dep_hash'))


def _flux_em_dependency(iface):
    """The Flux side the shared package's EM freshness comparison asks for (vcoif.em_status ``em_dependency``)."""
    return dict(status='ok', em_dep_hash=em_dependency_hash(iface), em_dep_version=EM_DEP_VERSION)


def em_status(iface, expected_solver=None):
    """``missing`` / ``stale`` / ``current``.  Flux is the only judge: the shared package's ``vcoif.em_status`` is called with
    this module's verdict (:func:`_em_verdict`) as ``authority``, which it returns unchanged."""
    return vcoif.em_status(iface, em_dependency=_flux_em_dependency,
                           authority=lambda doc: _em_verdict(doc, expected_solver))


def _em_verdict(iface, expected_solver=None):
    """``missing`` / ``stale`` / ``current``.

    current only when (1) em.assembly_hash equals passive.assembly_hash and em.ring_hash equals the
    interface ring hash of the present top_assembly gnd_ring / vdd_ring (the vco.interface.v1 rule, as
    config_post checks it); (2) the stored EM input fingerprint equals the one of the present passive
    geometry, Flux's rings built from the present rings, the present connection points and the recorded port
    contract; (3) the recorded solver is intact (its hash and the combined fingerprint) and meets the EMX
    policy (bottom contacts and source settings; ``expected_solver`` may pin process, layer map, executable
    hashes or frequencies).
    """
    _check(iface)
    passive = iface.get(PASSIVE) or {}
    em = passive.get('em')
    if not em:
        return 'missing'
    selection = em.get('numerics_selection')
    spec = passive.get('em_spec')
    if selection and (not spec or selection.get('band_hz') != [spec.get('f_min_hz'), spec.get('f_max_hz')]
                      or selection.get('f0_hz') != spec.get('f0_hz')
                      or selection.get('harmonics', 7) != spec.get('harmonics', 7)):
        return 'stale'
    if em.get('assembly_hash') != passive.get('assembly_hash') or em.get('ring_hash') != interface_ring_hash(iface):
        return 'stale'
    if em.get('em_dep_hash'):
        # Scheme b: only the EM dependency (EM_DEP_FIELDS) decides; whole-section hashes are reference (em_hints).
        if em['em_dep_hash'] != em_dependency_hash(iface):
            return 'stale'
    else:
        # Legacy records (no em_dep_hash): the whole Active / top_assembly sections of the solve must be
        # the present ones, and so must the assembly inputs.
        if not em.get('interface_sections') or em['interface_sections'] != present_sections(iface):
            return 'stale'
        result_like = dict(instances=[dict(name=m['name'], design=m.get('design')) for m in passive.get('magnets') or []],
                           options=passive.get('options'))
        if em.get('assembly_inputs_hash') != present_inputs_hash(iface, result_like):
            return 'stale'
    contract = passive.get('em_contract')
    solver = em.get('solver')
    if not contract or not solver or not em.get('inputs_fingerprint'):
        return 'stale'
    flux_ring = flux_ring_hash(iface, passive.get('options'))
    import magconn
    try:
        declared = magconn.normalize_shared((passive.get('options') or {}).get('shared_ground_conductors'))
        solved = magconn.normalize_shared(contract.get('shared_ground_conductors'))
    except ValueError:
        return 'stale'                      # a malformed stored declaration is never current
    if declared != solved:
        return 'stale'                      # the solved whitelist must be the declared one
    inputs = passive_top.em_fingerprint(passive.get('assembly_hash'), flux_ring, current_points(iface), contract)
    if inputs != em['inputs_fingerprint']:
        return 'stale'
    if passive_top.digest(solver) != em.get('solver_fingerprint') or \
            passive_top.combined_fingerprint(inputs, em['solver_fingerprint']) != em.get('fingerprint'):
        return 'stale'
    return 'stale' if solver_problem(solver, contract, expected_solver, selection=selection) else 'current'


# ------------------------------------------------------------------------------------------ EM dependency backfill
def _sha(path):
    return edautil.sha256_file(path)


def _flux_version():
    """Commit of this Flux: .git_head, else flux_version.identity (own git checkout only, else VERSION)."""
    root = Path(__file__).resolve().parent
    head = root / '.git_head'
    if head.is_file():
        return head.read_text().strip()
    import flux_version
    return flux_version.identity(root).get('commit') or 'unknown'


def gds_layer_bounds(gds, top, passive, layer_map, proc, with_polygons=False):
    """Per magnet, per conductor layer, the bbox of the metal of a frozen Passive_TOP GDS (Passive_TOP frame).

    Conductors: every conductor the EMX proc defines, named by the stream map's drawing LPP (e.g. drawing LPP 169/2 -> M9);
    pin / label shapes are not metal.  A shape belongs to the magnet whose ``passive.magnets[].bounds`` contains it
    (the magnets' bounds do not overlap); a shape in no magnet, or in more than one, is refused."""
    import shlex
    import magconn
    mapping = {}
    for line in Path(layer_map).read_text(encoding='utf-8', errors='replace').splitlines():
        tokens = shlex.split(line, comments=True)
        if len(tokens) >= 4:
            try:
                mapping.setdefault(tuple(tokens[:2]), (int(tokens[2]), int(tokens[3])))
            except ValueError:
                continue
    named = {lpp: name for (name, purpose), lpp in mapping.items() if purpose == 'drawing'}
    conductors = {tuple(v): named.get(tuple(v), 'proc:' + k)
                  for k, lpps in magconn.proc_stack(proc)['conductors'].items() for v in lpps}
    polys, _texts, _top = magconn.flatten_gds(gds, top)
    magnets = [(m['name'], _box2(m['bounds'])) for m in passive.get('magnets') or []]
    out, metal_polys = {}, {}
    for l, dt, pts in polys:
        layer = conductors.get((l, dt))
        if layer is None or len(pts) < 3:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        box = [[min(xs), min(ys)], [max(xs), max(ys)]]
        owners = [name for name, (lo, hi) in magnets if lo[0] - 1e-6 <= box[0][0] and box[1][0] <= hi[0] + 1e-6 and
                  lo[1] - 1e-6 <= box[0][1] and box[1][1] <= hi[1] + 1e-6]
        if len(owners) != 1:
            raise ValueError('GDS %s shape at %s belongs to %s magnets (bounds); cannot attribute it'
                             % (layer, box, len(owners) or 'no'))
        metal_polys.setdefault(owners[0], {}).setdefault(layer, []).append([[round(x, 6), round(y, 6)] for x, y in pts])
        old = out.setdefault(owners[0], {}).get(layer)
        if old:
            box = [[min(old[0][0], box[0][0]), min(old[0][1], box[0][1])], [max(old[1][0], box[1][0]), max(old[1][1], box[1][1])]]
        out[owners[0]][layer] = [[round(v, 6) for v in box[0]], [round(v, 6) for v in box[1]]]
    return (out, metal_polys) if with_polygons else out


def backfill_em_dep(interface_path, nport_path, passive_gds, passive_job=None, write=False, redo=False):
    """One-time backfill of ``em.em_dep_hash`` for an EM record written before scheme b.

    Refused unless the interface of the solve is fully recoverable: (1) the file's active / top_assembly section
    hashes equal ``em.interface_sections``; (2) the passive section is the assembly of ``em.assembly_hash`` (same
    hash, intact passive hash, EM input fingerprint of passive geometry + rings + points + contract equal to the
    record, nport metadata of the same solve); (3) the Passive GDS is the frozen one (sha256 of the passive export
    job).  layer_bounds come from that GDS, never from re-assembling with this Flux.  Returns the report; with
    ``write`` the file gets em.em_dep_hash, em.em_dep_version, passive.magnets[].layer_bounds and em.backfill
    (backup first)."""
    import datetime
    import shutil
    interface_path, nport_path, passive_gds = Path(interface_path), Path(nport_path), Path(passive_gds)
    iface = json.loads(interface_path.read_text())
    nport = json.loads(nport_path.read_text())
    _check(iface)
    passive = iface.get(PASSIVE) or {}
    em = passive.get('em') or {}
    checks, problems = [], []
    previous = None
    if em.get('em_dep_hash'):
        # ``redo``: a record backfilled under an older EM_DEP_VERSION is backfilled again (the former receipt is kept)
        if not redo:
            problems.append('the EM record already has em_dep_hash')
        elif em.get('em_dep_version') == EM_DEP_VERSION:
            problems.append('the EM record already has em_dep_hash of EM_DEP_VERSION %d' % EM_DEP_VERSION)
        elif not em.get('backfill'):
            problems.append('the em_dep_hash comes from a solve, not from a backfill: nothing to redo')
        else:
            previous = dict(em_dep_hash=em['em_dep_hash'], em_dep_version=em.get('em_dep_version'), backfill=em['backfill'])
            checks.append('redo of the EM_DEP_VERSION %s backfill (%s)' % (em.get('em_dep_version'), em['backfill'].get('utc')))
    sections = em.get('interface_sections')
    if not isinstance(sections, dict) or not sections:
        problems.append('the EM record has no interface_sections: the interface of the solve cannot be recovered')
    elif sections != present_sections(iface):
        changed = sorted(k for k in present_sections(iface) if sections.get(k) != present_sections(iface)[k])
        problems.append('active / top_assembly differ from the solve (sections %s)' % changed)
    else:
        checks.append('active / top_assembly section hashes equal em.interface_sections')
    if passive.get('assembly_hash') != em.get('assembly_hash') or not em.get('assembly_hash'):
        problems.append('passive.assembly_hash is not em.assembly_hash')
    elif passive.get('hash') != passive_top.digest({k: v for k, v in passive.items() if k not in ('revision', 'hash')}):
        problems.append('the passive section hash does not match its content')
    else:
        contract = passive.get('em_contract')
        inputs = passive_top.em_fingerprint(passive.get('assembly_hash'), flux_ring_hash(iface, passive.get('options')),
                                            current_points(iface), contract) if contract else None
        if inputs is None or inputs != em.get('inputs_fingerprint'):
            problems.append('the passive section (geometry, rings, points, port contract) is not the one of the EM solve')
        else:
            checks.append('passive section = assembly %s (EM input fingerprint reproduced)' % em['assembly_hash'][:12])
    if nport.get('assembly_hash') != em.get('assembly_hash') or nport.get('fingerprint') != em.get('fingerprint'):
        problems.append('the nport metadata is not the EM record\'s solve')
    else:
        checks.append('nport metadata = EM record (assembly hash and fingerprint)')
    job_path = Path(passive_job) if passive_job else next(
        (p for p in (passive_gds.parent / 'passive_stream' / 'job.json', nport_path.parent / 'run' / 'passive_stream' / 'job.json',
                     nport_path.parent / 'passive_stream' / 'job.json') if p.is_file()), None)
    gds_sha = _sha(passive_gds) if passive_gds.is_file() else None
    job = json.loads(job_path.read_text()) if job_path and job_path.is_file() else None
    if job is None:
        problems.append('no passive export job (frozen GDS sha256) found; pass --passive-job')
    elif gds_sha != (job.get('gds_audit') or {}).get('sha256'):
        problems.append('the Passive GDS sha256 %s is not the frozen %s (%s)' % (gds_sha, (job.get('gds_audit') or {}).get('sha256'), job_path))
    elif nport.get('passive_cell') and (job.get('source') or {}).get('cell') != nport.get('passive_cell'):
        problems.append('the Passive GDS cell %s is not the solve\'s Passive_TOP %s' % ((job.get('source') or {}).get('cell'),
                                                                                       nport.get('passive_cell')))
    else:
        checks.append('Passive GDS sha256 = frozen export audit (%s)' % job_path)
    report = dict(interface=str(interface_path), ok=not problems, checks=checks, problems=problems, written=False)
    if problems:
        return report
    for key in ('layer_map', 'process_file'):
        row = job['inputs'][key]
        if _sha(row['path']) != row['sha256']:
            report.update(ok=False, problems=['the %s of the export job changed since (%s)' % (key, row['path'])])
            return report
    layers, metal = gds_layer_bounds(passive_gds, job['source']['cell'], passive, job['inputs']['layer_map']['path'],
                                     job['inputs']['process_file']['path'], with_polygons=True)
    out = copy.deepcopy(iface)
    paths = leg_paths(iface)
    for magnet in out[PASSIVE]['magnets']:
        magnet['layer_bounds'] = layers.get(magnet['name'], {})
        magnet['metal'] = metal.get(magnet['name'], {})
        for leg in magnet.get('legs') or []:
            # the drawn centre line: the redrawn path of the solve's interface (polyline legs), else root -> free end
            if not leg.get('centerline'):
                ends = (leg.get('root'), leg.get('free_end'))
                straight = [list(e) for e in ends] if all(isinstance(e, (list, tuple)) and len(e) == 2 for e in ends) else None
                leg['centerline'] = paths.get((magnet['name'], leg['leg'])) or straight
    dep = em_dependency_hash(out)
    out[PASSIVE]['em']['em_dep_hash'] = dep
    out[PASSIVE]['em']['em_dep_version'] = EM_DEP_VERSION
    out[PASSIVE]['em']['backfill'] = dict(
        tool='interface_v1 backfill-em-dep', flux=_flux_version(), utc=datetime.datetime.utcnow().isoformat(timespec='seconds') + 'Z',
        interface=dict(path=str(interface_path), sha256=_sha(interface_path)),
        nport=dict(path=str(nport_path), sha256=_sha(nport_path)),
        passive_gds=dict(path=str(passive_gds), sha256=gds_sha, frozen_by=str(job_path)),
        layer_map=dict(job['inputs']['layer_map']), process_file=dict(job['inputs']['process_file']),
        checks=checks, em_dep_version=EM_DEP_VERSION,
        **({'redo_of': previous, 'note': 'EM_DEP_VERSION %d re-backfill of the version %s record' % (EM_DEP_VERSION, previous['em_dep_version'])}
           if previous else {}))
    out[PASSIVE]['hash'] = passive_top.digest({k: v for k, v in out[PASSIVE].items() if k not in ('revision', 'hash')})
    status = em_status(out)
    trial = copy.deepcopy(out)
    trial.setdefault('active', {})['decap_backfill_probe'] = 'changed'          # a change outside the dependency
    report.update(em_dep_hash=dep, layer_bounds=layers, em_status=status, em_status_after_decap_change=em_status(trial))
    if status != 'current' or report['em_status_after_decap_change'] != 'current':
        report.update(ok=False, problems=['after backfill em_status is %s / %s (expected current / current)'
                                          % (status, report['em_status_after_decap_change'])])
        return report
    if write:
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        backup = interface_path.with_name(interface_path.name + '.bak-' + stamp)
        shutil.copy2(str(interface_path), str(backup))
        tmp = interface_path.with_name(interface_path.name + '.tmp')
        tmp.write_text(json.dumps(out, indent=1))
        tmp.replace(interface_path)
        report.update(written=True, backup=str(backup))
    return report


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='vco.interface.v1 tools (Flux side).')
    sub = parser.add_subparsers(dest='command', required=True)
    fill = sub.add_parser('backfill-em-dep', help=backfill_em_dep.__doc__.split('\n')[0])
    fill.add_argument('interface')
    fill.add_argument('--nport', required=True)
    fill.add_argument('--passive-gds', required=True)
    fill.add_argument('--passive-job', help='the Passive export job.json (frozen GDS sha256); default: found beside the GDS / nport')
    fill.add_argument('--write', action='store_true', help='write (after a backup); default: dry run')
    fill.add_argument('--redo', action='store_true', help='backfill again a record backfilled under an older EM_DEP_VERSION')
    args = parser.parse_args(argv)
    report = backfill_em_dep(args.interface, args.nport, args.passive_gds, args.passive_job, args.write, args.redo)
    print(json.dumps(report, indent=1))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
