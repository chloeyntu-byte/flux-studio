"""Class-level passive generation (contract section 27, draft): coil body and legs as two stages.

    import passive_generic as pg
    coil = pg.generate('inductor', 'octagonal_inductor', params, technology=tech)            # coil only
    full = pg.generate('inductor', 'octagonal_inductor', params, technology=tech,
                       legs={'P': {'length': 80}, 'N': {'length': 80}})                       # coil + legs
    pg.assemble_interface(iface, tech, legs=False)    # Passive_TOP of every magnet, coil only
    pg.assemble_interface(iface, tech, legs=True)     # with the Active legs (re-rooted to the coil when it moved)

The coil stage is ``flux_api.generate`` with the shortest leg stub (``leg_length`` at its minimum); the leg stage
attaches straight or polyline legs to the coil terminals through the Passive_TOP assembly (passive_top.assemble), so
the legs, pins and checks are the same ones the interface flow uses.  Ports are reported by standard name (P / N /
CT, P1 / P2 / S1 / S2 / PCT / SCT) next to the Flux pin IDs.
"""
import copy

import passive_registry as reg
import structures

GENERATE_SCHEMA = 'flux.passive.generate.v1'
INTERFACE_SCHEMA = 'flux.passive.interface_assembly.v1'


def _leg_length_min(structure):
    import flux_api
    field = next((f for f in flux_api._models()[structure]['parameter_schema'] if f['name'] == 'leg_length'), None)
    return float(field['min']) if field and field.get('min') is not None else None


def coil_design(design):
    """The design with the shortest leg stub (the coil body stage)."""
    out = copy.deepcopy(design)
    stub = _leg_length_min(out['model'])
    if stub is not None:
        out.setdefault('parameters', {})['leg_length'] = stub
    return out


def standard_ports(structure, pins):
    """{std port: [pin records]} of generated pins (the TAP of a lateral lead has two same-name pins)."""
    table = reg.port_table(structure)
    by_pin = {}
    for pin in pins or []:
        by_pin.setdefault(pin['name'], []).append(pin)
    return {std: by_pin[item['pin']] for std, item in table.items() if item['pin'] in by_pin}


def generate(cls, structure, params, legs=None, pgs=None, ring=None, technology=None, layers=None, name='MAGNET',
             include_geometry=True):
    """Class-level generation of one magnet.

    ``params`` are the structure's own parameters (um; catalog names), ``pgs`` / ``ring`` the shared dicts
    (passive_registry.SHARED), ``layers`` role -> metal.  ``legs`` None: the coil body only (shortest leg stub, no
    leg pins).  ``legs`` {std port: spec}: the leg stage on top -- spec ``{length}`` (straight, along the pin's
    access direction, from the coil terminal), or ``{path, width?}`` (polyline from the terminal, magnet frame),
    optional ``width`` / ``min_width`` and ``pins`` (leg pin rows as in flux.assembly.v1 ``leg_pins``).
    Returns ``flux.passive.generate.v1`` with ``ports`` {std: pins}, ``design``, ``coil`` and, with legs, ``assembly``.
    """
    out = dict(schema=GENERATE_SCHEMA, ok=False, errors=[], warnings=[], **{'class': cls}, structure=structure,
               stage='coil')
    if cls not in reg.CLASSES:
        out['errors'].append(dict(code='unknown_class', message='Unknown passive class %r.' % cls))
        return out
    if structure not in reg.STRUCTURE_DATA:
        out['errors'].append(dict(code='unknown_structure', message='Structure %s is not available. %s' % (structure, structures.missing_pack(structure))))
        return out
    if reg.structure_class(structure) != cls:
        out['errors'].append(dict(code='class_mismatch', message='%s is a %s, not a %s.'
                                  % (structure, reg.structure_class(structure), cls)))
        return out
    try:
        design = reg.build_design(structure, params, layers=layers, pgs=pgs, ring=ring)
    except ValueError as exc:
        out['errors'].append(dict(code='invalid_shared', message=str(exc)))
        return out
    import flux_api
    coil = flux_api.generate(coil_design(design), technology, include_geometry=include_geometry)
    out.update(design=coil.get('design') or design, coil=coil, ok=bool(coil.get('ok')),
               errors=list(coil.get('errors', [])), warnings=list(coil.get('warnings', [])),
               ports=standard_ports(structure, coil.get('pins')), pins=coil.get('pins', []))
    if not out['ok'] or not legs:
        return out
    return attach_legs(out, legs, technology, name=name, include_geometry=include_geometry)


def _root(pin):
    """Leg root on the coil terminal: the pin box edge nearest the coil and the pin's centre across."""
    (x0, y0), (x1, y1) = pin['bbox']
    side = pin.get('access_direction')
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    root = {'bottom': [cx, y1], 'top': [cx, y0], 'left': [x1, cy], 'right': [x0, cy]}.get(side)
    width = (x1 - x0) if side in ('bottom', 'top') else (y1 - y0)
    return root, width, side


def attach_legs(coil_result, legs, technology, name='MAGNET', include_geometry=True):
    """The leg stage: legs from the coil terminals (standard ports), assembled as a one-magnet Passive_TOP."""
    import flux_api
    import passive_top
    out = copy.deepcopy(coil_result)
    out['stage'] = 'coil+legs'
    structure = out['structure']
    table = reg.port_table(structure)
    overrides, pins = {}, {}
    for std, spec in (legs or {}).items():
        if std not in table:
            out['ok'] = False
            out['errors'].append(dict(code='unknown_port', message='%s has no standard port %s.' % (structure, std)))
            continue
        pin_id = table[std]['pin']
        coil_pins = out['ports'].get(std) or []
        if not coil_pins:
            out['ok'] = False
            out['errors'].append(dict(code='port_not_drawn', message='Port %s (%s) is not drawn by the coil.' % (std, pin_id)))
            continue
        root, width, side = _root(coil_pins[0])
        if root is None:
            out['ok'] = False
            out['errors'].append(dict(code='leg_root_internal',
                                      message='Port %s has an internal pin (access %s): no leg can be attached.'
                                              % (std, coil_pins[0].get('access_direction'))))
            continue
        item = {}
        if spec.get('path'):
            item['path'] = [list(root)] + [list(p) for p in spec['path']]
        else:
            dx, dy = passive_top.DIRECTIONS[side]
            length = float(spec['length'])
            item['path'] = [list(root), [round(root[0] + dx * length, 9), round(root[1] + dy * length, 9)]]
        item['width'] = float(spec.get('width') or width)
        if spec.get('min_width') is not None:
            item['min_width'] = float(spec['min_width'])
        overrides[pin_id] = item
        if spec.get('pins'):
            pins[pin_id] = copy.deepcopy(spec['pins'])
    if not out['ok']:
        return out
    instance = dict(name=name, design=coil_design(out['design']), origin=[0, 0], orientation='R0', legs=overrides,
                    leg_pins=pins or None)
    assembly = dict(schema=passive_top.SCHEMA, cell=name + '_PASSIVE', instances=[instance],
                    options={'reference': 'fixed'})
    result = flux_api.generate_assembly(assembly, technology)
    out['assembly'] = result if include_geometry else {k: v for k, v in result.items() if k != 'geometry'}
    out['ok'] = bool(result.get('ok'))
    out['errors'] = list(result.get('errors', []))
    out['warnings'] = out['warnings'] + list(result.get('warnings', []))
    out['pins'] = result.get('pins', [])
    out['legs'] = (result.get('instances') or [{}])[0].get('legs')
    return out


# ------------------------------------------------------------------------------------------------ interface level
def coil_pins(magnet, technology):
    """{Flux pin: pin record} of a magnet's coil stage (magnet frame)."""
    import flux_api
    built = flux_api.generate(coil_design(reg.magnet_design(magnet)), technology, include_geometry=False)
    return {p['name']: p for p in built.get('pins', [])} if built.get('ok') else {}


def interface_pins(magnet, technology):
    """{Flux pin: pin record} of a magnet's full design (its own leg_length; magnet frame)."""
    import flux_api
    built = flux_api.generate(reg.magnet_design(magnet), technology, include_geometry=False)
    return {p['name']: p for p in built.get('pins', [])} if built.get('ok') else {}


REROOT_CODES = ('assembly_leg_disconnected', 'assembly_leg_over_coil')


def _failed_legs(result):
    """{(magnet, leg)} named by the leg errors a re-root can cure."""
    import re
    out = set()
    for error in result.get('errors', []):
        if error.get('code') in REROOT_CODES:
            match = re.search(r'leg (\w+)', error.get('message', ''))
            if match:
                out.add((error.get('instance'), match.group(1)))
    return out


def reroot_legs(assembly, iface, technology, only=None):
    """Move the root of every redrawn leg to the coil terminal it starts from (in place on ``assembly``).

    Active fixes a straight leg by its x span, its root box (the coil terminal it was planned against) and its far
    end; a new coil (another structure or size) moves the terminal.  The leg keeps its span and far end; its first
    point moves along the first segment onto the new terminal's root edge.  Returns one record per moved leg
    ``{magnet, leg, old, new, delta_um}``; a leg whose first segment does not run along the terminal's access
    direction is reported with ``code: leg_reroot_unsupported`` and left as it is.
    """
    import interface_v1
    import passive_top
    frame_magnets = {m['name']: m for m in (iface.get('passive') or {}).get('magnets', [])}
    records = []
    for instance in assembly.get('instances', []):
        if not instance.get('legs'):
            continue
        magnet = frame_magnets.get(instance['name'], dict(name=instance['name'], design=instance['design']))
        magnet = dict(magnet, design=instance['design'])
        magnet.pop('params', None)
        magnet['structure'] = instance['design'].get('model')
        pins = interface_pins(magnet, technology)
        place = passive_top.Transform(instance.get('origin', [0, 0]), instance.get('orientation', 'R0'))
        for leg, spec in instance['legs'].items():
            if only is not None and (instance['name'], leg) not in only:
                continue
            pin = pins.get(leg)
            path = spec.get('path')
            if pin is None or not path or len(path) < 2:
                continue
            local_root, _width, side = _root(pin)
            if local_root is None:
                continue
            root = place.point(local_root)
            direction = place.direction(side)
            (x0, y0), (x1, y1) = path[0], path[1]
            along_x = abs(x1 - x0) > 1e-9 and abs(y1 - y0) <= 1e-9
            along_y = abs(y1 - y0) > 1e-9 and abs(x1 - x0) <= 1e-9
            if direction in ('bottom', 'top') and along_y:
                new = [x0, root[1]]
                delta = new[1] - y0
            elif direction in ('left', 'right') and along_x:
                new = [root[0], y0]
                delta = new[0] - x0
            else:
                records.append(dict(magnet=instance['name'], leg=leg, code='leg_reroot_unsupported',
                                    message='first segment does not run along the terminal access direction %s' % direction))
                continue
            if abs(delta) <= 1e-9:
                continue
            spec['path'] = [new] + [list(p) for p in path[1:]]
            records.append(dict(magnet=instance['name'], leg=leg, old=list(path[0]), new=new, delta_um=round(delta, 6)))
    return records


def assemble_interface(iface, technology, legs=True, reroot=False, designs=None, options=None, include_geometry=True):
    """Passive_TOP of an interface, with the Active legs (``legs=True``) or the coil bodies only (``legs=False``).

    ``legs=False``: every magnet at its placement, coil stage, no legs, no connection-point pins, no PGS lead
    (not a contract Passive_TOP: for viewing, coil-only EM and the quick models).  ``legs=True``:
    interface_v1.assembly_from_interface (contract mode); ``reroot=True`` moves the leg roots onto the coil
    terminals first (see :func:`reroot_legs`; needed after a structure switch that moved a terminal);
    ``reroot='auto'`` assembles as written and re-roots only the legs that then fail to meet their coil
    (``assembly_leg_disconnected`` / ``assembly_leg_over_coil``).
    Returns the assembly result plus ``stage``, ``reroot`` and ``ports`` ({magnet: {std port: [pin names]}}).
    """
    import flux_api
    import interface_v1
    import passive_top
    if legs:
        asm = interface_v1.assembly_from_interface(iface, designs=designs, options=options)
        records, stage = [], 'coil+legs'
        if reroot == 'auto':
            first = flux_api.generate_assembly(copy.deepcopy(asm), technology)
            failed = _failed_legs(first)
            if failed:
                records = reroot_legs(asm, iface, technology, only=failed)
            else:
                asm = None
                result = first
        elif reroot:
            records = reroot_legs(asm, iface, technology)
    else:
        passive = iface.get('passive') or {}
        frame_cell = passive.get('cell') or ((iface.get('top') or {}).get('cell', 'TOP') + '_PASSIVE')
        instances = []
        for magnet in passive.get('magnets', []):
            design = coil_design((designs or {}).get(magnet['name']) or reg.magnet_design(magnet))
            # pin names are unique over the cell: every leg's pin becomes <magnet>__<standard port>
            rename = {}
            if design.get('model') in reg.STRUCTURE_DATA:
                built = flux_api.generate(design, technology, include_geometry=False)
                table = reg.port_table(design['model'])
                for std, item in table.items():
                    drawn = [p for p in built.get('pins', []) if p['name'] == item['pin']]
                    if drawn and drawn[0].get('access_direction') in passive_top.DIRECTIONS:
                        rename[item['pin']] = [dict(name='%s__%s' % (magnet['name'], std), ratio=0.0, length=1.0)]
            instances.append(dict(name=magnet['name'], design=design, origin=magnet.get('origin', [0, 0]),
                                  orientation=magnet.get('orientation', 'R0'), leg_pins=rename or None))
        asm = dict(schema=passive_top.SCHEMA, cell=frame_cell, instances=instances,
                   options=dict({'reference': 'fixed'}, **(options or {})))
        records, stage = [], 'coil'
    if asm is not None:
        result = flux_api.generate_assembly(asm, technology)
    if not include_geometry:
        result = {k: v for k, v in result.items() if k != 'geometry'}
    result['stage'] = stage
    result['reroot'] = records
    result['interface_schema'] = INTERFACE_SCHEMA
    ports = {}
    for instance in result.get('instances') or []:
        structure = (instance.get('design') or {}).get('model')
        if structure not in reg.STRUCTURE_DATA:
            continue
        table = reg.port_table(structure)
        pin_std = {item['pin']: std for std, item in table.items()}
        entry = {}
        for pin in result.get('pins', []):
            if pin.get('instance') != instance['name']:
                continue
            std = pin_std.get(pin.get('leg') or pin.get('name'))
            if std:
                entry.setdefault(std, []).append(pin['name'])
        ports[instance['name']] = {k: sorted(v) for k, v in entry.items()}
    result['ports'] = ports
    return result


def leg_model_inputs(iface, magnet_name):
    """Per standard port the leg geometry Active fixed (for the segmented-leg model, PLAN section 3):
    ``{std: {leg, length_um, width_um, direction, polyline}}``; lengths from the root to the farthest point."""
    passive = {m['name']: m for m in (iface.get('passive') or {}).get('magnets', [])}
    magnet = passive.get(magnet_name)
    if magnet is None:
        raise ValueError('Unknown magnet %s.' % magnet_name)
    structure = reg.magnet_structure(magnet)
    out = {}
    for item in (iface.get('active') or {}).get('legs') or []:
        if item.get('magnet') != magnet_name:
            continue
        pin = reg.resolve_leg(structure, item.get('leg'))
        std = reg.pin_port(structure, pin)
        if item.get('path_um'):
            path = item['path_um']
            length = sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(path, path[1:]))
            width = item.get('width_um') or item.get('min_width_um')
            out[std or pin] = dict(leg=pin, length_um=round(length, 6), width_um=width, direction=item.get('direction'),
                                   polyline=True)
        elif item.get('x_span_um') and item.get('root_box') and item.get('farthest_point_y_um') is not None:
            x0, x1 = sorted(float(v) for v in item['x_span_um'])
            (bx0, by0), (bx1, by1) = item['root_box']
            down = item.get('direction', 'down') == 'down'
            root_y = max(by0, by1) if down else min(by0, by1)
            out[std or pin] = dict(leg=pin, length_um=round(abs(float(item['farthest_point_y_um']) - root_y), 6),
                                   width_um=round(x1 - x0, 6), direction=item.get('direction', 'down'), polyline=False,
                                   min_length_um=item.get('min_length_um'))
    return out


def apply_active_requests(iface, requests):
    """A copy of ``iface`` with the connection points of ``requests`` (switch ``active_requests``) moved to their
    proposed landing -- what the layout generator has to do in its re-plan; for dry runs only (Flux never writes ``active``)."""
    out = copy.deepcopy(iface)
    by_name = {r['connection_point']: r for r in requests or []}
    for point in (out.get('active') or {}).get('connection_points') or []:
        request = by_name.get(point.get('name'))
        if request is None:
            continue
        box = [list(request['proposed_bbox'][0]), list(request['proposed_bbox'][1])]
        point['at'] = list(request['proposed_at'])
        point['layer'] = request.get('layer', point.get('layer'))
        if 'bbox' in point:
            point['bbox'] = copy.deepcopy(box)
        if 'rects' in point:
            point['rects'] = [copy.deepcopy(box)]
        if 'contact_rects' in point:
            point['contact_rects'] = [copy.deepcopy(box)]
        point['replanned'] = 'dry-run: ' + request.get('reason', '')
    return out
