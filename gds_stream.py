"""Minimal GDSII writer for Flux geometry (dry runs and tests; the signed-off stream comes from Virtuoso).

    gds_stream.write(path, cell, geometry, layer_map=gds_stream.default_layer_map(technology), pins=result['pins'])

Writes every polygon of ``geometry`` (``{polygons: [{layer, points}], vias: [...]}``) as a BOUNDARY on
``layer_map[layer]``, each via array as its enclosure rectangles on the two metals and, when the cut layer is mapped,
one cut-array outline, and every pin as a BOUNDARY with the pin name in a TEXT on ``pin_map`` (default: the metal
layer, datatype 251 / texttype 251).  Units: 1 nm database unit, coordinates in um.  Returns a small receipt.
"""
import datetime
import math
import struct


def _real8(value):
    if value == 0:
        return b'\0' * 8
    sign = 0x80 if value < 0 else 0
    value = abs(value)
    exponent = int(math.floor(math.log(value, 16))) + 1
    mantissa = value / 16.0 ** exponent
    while mantissa >= 1.0:
        mantissa /= 16.0
        exponent += 1
    while mantissa < 1.0 / 16:
        mantissa *= 16.0
        exponent -= 1
    m = int(round(mantissa * 2 ** 56))
    if m >= 2 ** 56:
        m //= 16
        exponent += 1
    return struct.pack('>B', sign | (exponent + 64)) + m.to_bytes(7, 'big')


def _record(kind, dtype, body=b''):
    return struct.pack('>HBB', 4 + len(body), kind, dtype) + body


def _ascii(text):
    data = text.encode('ascii')
    return data + (b'\0' if len(data) % 2 else b'')


def _xy(points):
    pts = [(int(round(x * 1000)), int(round(y * 1000))) for x, y in points]
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    return b''.join(struct.pack('>ii', x, y) for x, y in pts)


def _boundary(layer, datatype, points):
    return (_record(0x08, 0) + _record(0x0D, 2, struct.pack('>h', layer)) + _record(0x0E, 2, struct.pack('>h', datatype)) +
            _record(0x10, 3, _xy(points)) + _record(0x11, 0))


def _text(layer, texttype, at, string):
    return (_record(0x0C, 0) + _record(0x0D, 2, struct.pack('>h', layer)) + _record(0x16, 2, struct.pack('>h', texttype)) +
            _record(0x10, 3, _xy([at])[:8]) + _record(0x19, 6, _ascii(string)) + _record(0x11, 0))


def _rect(box):
    (x0, y0), (x1, y1) = box
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def default_layer_map(technology):
    """{metal: (number, 0)} from a Flux technology dict / snapshot (layers[].number)."""
    tech = technology.get('_tech', technology) if isinstance(technology, dict) else {}
    return {item['name']: (int(item['number']), 0) for item in tech.get('layers', []) if item.get('number') is not None}


def write(path, cell, geometry, layer_map, pins=(), pin_map=None, library='FLUXDRY', cuts='outline'):
    """``cuts='outline'`` (default) streams one cut-array outline per via; ``cuts='array'`` the individual cuts
    (magconn.via_cuts), for a foundry DRC of a dry-run stream (e.g. a rule that fixes the cut size)."""
    stamp = datetime.datetime(2000, 1, 1).timetuple()[:6]
    date = struct.pack('>12h', *(stamp + stamp))
    out = [_record(0x00, 2, struct.pack('>h', 600)), _record(0x01, 2, date), _record(0x02, 6, _ascii(library)),
           _record(0x03, 5, _real8(1e-3) + _real8(1e-9)), _record(0x05, 2, date), _record(0x06, 6, _ascii(cell))]
    receipt = dict(polygons=0, via_enclosures=0, cuts=0, pins=0, unmapped=set())
    for poly in geometry.get('polygons', []):
        layer = layer_map.get(poly['layer'])
        if layer is None:
            receipt['unmapped'].add(poly['layer'])
            continue
        out.append(_boundary(layer[0], layer[1], poly['points']))
        receipt['polygons'] += 1
    import magconn
    for via in geometry.get('vias', []):
        for side in ('lower', 'upper'):
            layer = layer_map.get(via[side])
            if layer is None:
                receipt['unmapped'].add(via[side])
                continue
            out.append(_boundary(layer[0], layer[1], _rect(magconn.via_box(via, side))))
            receipt['via_enclosures'] += 1
        cut = layer_map.get(via.get('cut_layer'))
        if cut is not None and cuts == 'array':
            for points in magconn.via_cuts(via):
                out.append(_boundary(cut[0], cut[1], points))
                receipt['cuts'] += 1
        elif cut is not None and via.get('bbox'):
            out.append(_boundary(cut[0], cut[1], _rect(via['bbox'])))
            receipt['cuts'] += 1
    for pin in pins or []:
        metal = layer_map.get(pin['layer'])
        target = (pin_map or {}).get(pin['layer']) or (metal and (metal[0], 251))
        if target is None:
            receipt['unmapped'].add(pin['layer'])
            continue
        out.append(_boundary(target[0], target[1], _rect(pin['bbox'])))
        out.append(_text(target[0], target[1], pin['center'], pin['name']))
        receipt['pins'] += 1
    out += [_record(0x07, 0), _record(0x04, 0)]
    data = b''.join(out)
    with open(path, 'wb') as handle:
        handle.write(data)
    receipt['unmapped'] = sorted(receipt['unmapped'])
    receipt.update(path=str(path), cell=cell, bytes=len(data))
    return receipt
