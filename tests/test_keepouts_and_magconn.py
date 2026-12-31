"""the real-metal connectivity checker (magconn)."""
import copy
import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import flux_api
import interface_v1
import leg_pins
import magconn
import passive_top
import ds_compat
from test_interface_v1 import TECH, fake_nport, interface, hier_call


def nm(metals):
    """Engine input: integer nm coordinates (magconn.SCALE)."""
    return [(layer, magconn._nm(points)) for layer, points in metals]


def rect(x0, y0, x1, y1):
    return passive_top._rect_points([[x0, y0], [x1, y1]])


def spacing_errors(keep, points):
    k = dict(layer='M9', bbox=keep, name='ACTIVE', net='SAME')
    shape = dict(layer='M9', points=points, instance='TANK', part='body', net='SAME')
    issues, _ = passive_top.check_constraints([], [shape], [], dict(keepouts=[k], _rules={l['name']: l for l in TECH['layers']}), .005)
    return [x['code'] for x in issues]


class KeepoutSpacingTests(unittest.TestCase):
    """P2-2: exact Euclidean distance (edges and corners), no raster; abutting outside a landing is reported."""
    def test_landing_contact_is_the_connection(self):
        k = dict(layer='M9', bbox=[[0., 0.], [4., 4.]], name='ACTIVE')
        shape = dict(layer='M9', points=rect(2., 0., 6., 4.), instance='TANK', part='legs')
        rules = {l['name']: l for l in TECH['layers']}
        issues, _ = passive_top.check_constraints([], [shape], [], dict(keepouts=[k], _rules=rules,
                                                  _landings=[dict(layer='M9', bbox=[[2., 0.], [4., 4.]])]), .005)
        self.assertEqual([x['code'] for x in issues], [])

    def test_time_does_not_grow_with_area(self):
        times = []
        for size in (10., 200.):
            t = time.perf_counter()
            self.assertIn('assembly_keepout_spacing', spacing_errors([[0., 0.], [size, size]], rect(size + .1, 2., size + 4.1, 6.)))
            times.append(time.perf_counter() - t)
        self.assertLess(times[1], 0.5)

class SectionStalenessTests(unittest.TestCase):
    """P2-3: tightened Active constraints with unchanged geometry; legacy metadata without section hashes."""
    def setUp(self):
        self.original = interface()
        self.original['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(self.original)
        self.old = flux_api.generate_assembly(interface_v1.assembly_from_interface(self.original), TECH)
        self.assertTrue(self.old['ok'], self.old['errors'])
        self.nport = fake_nport(self.old, touchstone='archived.s7p')

    def tightened(self, what):
        changed = copy.deepcopy(self.original)
        if what == 'length':
            changed['active']['legs'][0]['min_length_um'] = 1000.
        else:
            changed['active']['leg_gaps'][0]['min_gap_um'] = 1000.
        changed['active']['hash'] = passive_top.digest({k: v for k, v in changed['active'].items() if k not in ('revision', 'hash')})
        new = flux_api.generate_assembly(interface_v1.assembly_from_interface(changed), TECH)
        self.assertTrue(new['ok'], new['errors'])
        self.assertEqual(new['geometry_hash'], self.old['geometry_hash'])
        return changed, new

    def test_old_nport_after_tightening(self):
        for what in ('length', 'gap'):
            with self.subTest(what=what):
                changed, new = self.tightened(what)
                # legs / leg_gaps are EM dependency fields: the old nport is refused (scheme b) -- never current
                with self.assertRaises(ValueError):
                    interface_v1.write_passive(changed, new, self.nport)
                fresh = interface_v1.write_passive(changed, new, fake_nport(new, touchstone='new.s7p'))
                self.assertEqual(interface_v1.em_status(fresh), 'current')

    def test_legacy_metadata_is_stale(self):
        legacy = {k: v for k, v in self.nport.items() if k not in ('interface_sections', 'em_dep_hash')}   # former format
        written = interface_v1.write_passive(self.original, self.old, legacy)
        self.assertEqual(interface_v1.em_status(written), 'stale')
        self.assertEqual(written['passive']['em']['assembly_hash'], 'invalidated')
        current = interface_v1.write_passive(self.original, self.old, self.nport)
        self.assertEqual(interface_v1.em_status(current), 'current')

    def test_downstream_agrees(self):
        hier = ds_compat.shared_hier()
        legacy = {k: v for k, v in self.nport.items() if k not in ('interface_sections', 'em_dep_hash')}
        self.assertEqual(hier_call(hier.em_status, interface_v1.write_passive(self.original, self.old, legacy)), 'stale')
        changed, new = self.tightened('length')
        with self.assertRaises(ValueError):                 # refused before any reader could take it as current
            interface_v1.write_passive(changed, new, self.nport)


class OffsetLandingWidthTests(unittest.TestCase):
    """P2-4: auto width = 2 x the largest normal distance of the landing corners from the centre line."""
    def test_offset_diagonal_landing(self):
        def top(x, y):
            return [x + 100., y + 50.]
        iface = interface()
        iface['active']['legs'].append(dict(magnet='IND_TAIL', leg='L2', min_width_um=3.96,
                                            path_um=[top(-9, 296), top(-9, 310), top(-29, 330), top(-29, 348)]))
        point = next(p for p in iface['active']['connection_points'] if p['name'] == 'SN__VSS')
        point.update(at=top(-18, 321), bbox=[top(-20, 319), top(-16, 323)])
        asm = interface_v1.assembly_from_interface(iface)
        width = asm['instances'][1]['legs']['L2']['width']
        self.assertAlmostEqual(width, 2 * (2 * 2 ** 0.5 + 2 ** 0.5 / 2 * 2), places=4)        # 8.485
        out = flux_api.generate_assembly(asm, TECH)
        self.assertTrue(out['ok'], out['errors'])


def _gds(cells):
    """Minimal GDS writer: ``cells`` {name: dict(polys=[(l, dt, pts um)], texts=[(l, dt, s, xy)], refs=[(name, xy)])}."""
    def rec(kind, dtype, body=b''):
        return struct.pack('>HBB', 4 + len(body), kind, dtype) + body

    def real8(value):
        if value == 0:
            return b'\0' * 8
        exp = 64
        while value >= 1:
            value /= 16.0
            exp += 1
        while value < 1 / 16.0:
            value *= 16.0
            exp -= 1
        return bytes([exp]) + int(value * (1 << 56)).to_bytes(7, 'big')

    def xy(points):
        return b''.join(struct.pack('>ii', int(round(x * 1000)), int(round(y * 1000))) for x, y in points)

    def name(s):
        b = s.encode('ascii')
        return b + (b'\0' if len(b) % 2 else b'')
    out = rec(0, 2, struct.pack('>h', 600)) + rec(1, 2, b'\0' * 24) + rec(2, 6, name('LIB')) + rec(3, 5, real8(1e-3) + real8(1e-9))
    for cell, body in cells.items():
        out += rec(5, 2, b'\0' * 24) + rec(6, 6, name(cell))
        for l, dt, pts in body.get('polys', []):
            out += rec(8, 0) + rec(13, 2, struct.pack('>h', l)) + rec(14, 2, struct.pack('>h', dt)) + rec(16, 3, xy(list(pts) + [pts[0]])) + rec(17, 0)
        for l, dt, pts, prop in body.get('pins', []):
            out += (rec(8, 0) + rec(13, 2, struct.pack('>h', l)) + rec(14, 2, struct.pack('>h', dt)) + rec(16, 3, xy(list(pts) + [pts[0]]))
                    + rec(43, 2, struct.pack('>h', 1)) + rec(44, 6, name(prop)) + rec(17, 0))
        for l, dt, s, at in body.get('texts', []):
            out += rec(12, 0) + rec(13, 2, struct.pack('>h', l)) + rec(22, 2, struct.pack('>h', dt)) + rec(16, 3, xy([at])) + rec(25, 6, name(s)) + rec(17, 0)
        for ref, at in body.get('refs', []):
            out += rec(10, 0) + rec(18, 6, name(ref)) + rec(16, 3, xy([at])) + rec(17, 0)
        out += rec(7, 0)
    return out + rec(4, 0)


class MagconnTests(unittest.TestCase):
    def test_contact_kinds(self):
        a = rect(0, 0, 2, 2)
        for name, b, joined in [('overlap', rect(1, 1, 3, 3), True), ('edge', rect(2, 0, 4, 2), True),
                                ('corner only', rect(2, 2, 4, 4), False), ('gap', rect(2.005, 0, 4, 2), False)]:
            with self.subTest(name=name):
                comp, _ = magconn.exact_components(nm([('M9', a), ('M9', b)]), [])
                self.assertEqual(comp[0] == comp[1], joined)

    def test_via_joins_layers(self):
        metals = [('M8', rect(0, 0, 4, 4)), ('M9', rect(0, 0, 4, 10))]
        comp, dangling = magconn.exact_components(nm(metals), [('M8', 'M9', magconn._nm(rect(1, 1, 2, 2)))])
        self.assertEqual(comp[0], comp[1])
        self.assertEqual(dangling, [])
        comp, dangling = magconn.exact_components(nm(metals), [('M8', 'M9', magconn._nm(rect(1, 5, 2, 6)))])
        self.assertNotEqual(comp[0], comp[1])
        self.assertEqual(len(dangling), 1)

    def test_gds_check_both_engines(self):
        geometry = dict(polygons=[dict(layer='M9', net='W', points=rect(0, 0, 10, 2)), dict(layer='M9', net='W', points=rect(8, 0, 10, 20)),
                                  dict(layer='M8', net='W', points=rect(0, 18, 10, 20))],
                        vias=[dict(lower='M8', upper='M9', cut_layer='VIA8', net='W', origin=[9.0, 19.0], rows=1, columns=1,
                                   cut_size=[0.4, 0.4], cut_spacing=[0.4, 0.4], lower_enclosure=[0.3, 0.3], upper_enclosure=[0.3, 0.3])],
                        ports=[dict(name='A', net='W', layer='M9', role='signal', bbox=[[0, 0], [2, 2]]),
                               dict(name='B', net='W', layer='M8', role='signal', bbox=[[0, 18], [2, 20]])])
        mapping = {('M9', 'drawing'): (125, 0), ('M9', 'pin'): (168, 0), ('M8', 'drawing'): (118, 0), ('M8', 'pin'): (165, 0),
                   ('VIA8', 'drawing'): (138, 0)}
        spec = magconn.gds_spec(geometry, mapping)
        cut = [(138, 0, rect(8.8, 18.8, 9.2, 19.2)), (118, 0, rect(8.5, 18.5, 9.5, 19.5)), (125, 0, rect(8.5, 18.5, 9.5, 19.5))]
        good = dict(TOP=dict(polys=[(125, 0, rect(0, 0, 10, 2)), (125, 0, rect(8, 0, 10, 20)), (118, 0, rect(0, 18, 10, 20))],
                             texts=[(168, 0, 'A', (1, 1)), (165, 0, 'B', (1, 19))], refs=[('V', (0, 0))]),
                    V=dict(polys=cut))
        broken = copy.deepcopy(good)
        broken['TOP']['polys'][1] = (125, 0, rect(8, 2.5, 10, 20))           # 0.5 um gap in the M9 riser
        engines = ['flux-exact'] + (['shapely'] if magconn.engine() == 'shapely' else [])
        with tempfile.TemporaryDirectory(prefix='magconn-') as tmp:
            for label, cells, ok in (('good', good, True), ('broken', broken, False)):
                path = Path(tmp) / (label + '.gds')
                path.write_bytes(_gds(cells))
                for method in engines:
                    with self.subTest(case=label, method=method):
                        report = magconn.check_gds(path, spec, method=method, top='TOP')
                        self.assertEqual(report['ok'], ok, report['problems'])
                        if not ok:
                            self.assertEqual(report['nets']['W']['components'], 2)

    def test_native_property_pins(self):
        """EM cells stream their pins as shapes with property 1 ("T P__0 A inputOutput"), not as TEXT."""
        geometry = dict(polygons=[dict(layer='M9', net='W', points=rect(0, 0, 10, 2))], vias=[],
                        ports=[dict(name='A', net='W', layer='M9', role='signal', bbox=[[0, 0], [2, 2]])])
        spec = magconn.gds_spec(geometry, {('M9', 'drawing'): (125, 0)})
        engines = ['flux-exact'] + (['shapely'] if magconn.engine() == 'shapely' else [])
        with tempfile.TemporaryDirectory(prefix='magconn-') as tmp:
            for where, ok in (((0, 0, 2, 2), True), ((20, 0, 22, 2), False)):
                path = Path(tmp) / ('pin%d.gds' % where[0])
                path.write_bytes(_gds(dict(TOP=dict(polys=[(125, 0, rect(0, 0, 10, 2))] + ([] if ok else [(125, 0, rect(20, 0, 22, 2))]),
                                                    pins=[(125, 0, rect(*where), 'T P__0 A inputOutput')]))))
                for method in engines:
                    with self.subTest(ok=ok, method=method):
                        report = magconn.check_gds(path, spec, method=method, top='TOP')
                        self.assertEqual(report['ok'], ok, report['problems'])

    def test_geometry_check_flags_pin_off_component(self):
        geometry = dict(polygons=[dict(layer='M9', net='W', points=rect(0, 0, 10, 2)), dict(layer='M9', net='W', points=rect(20, 0, 30, 2))],
                        vias=[], ports=[dict(name='A', net='W', layer='M9', role='signal', bbox=[[0, 0], [2, 2]])])
        report = magconn.check_geometry(geometry)
        self.assertFalse(report['ok'])
        self.assertEqual(report['nets']['W']['components'], 2)


if __name__ == '__main__':
    unittest.main()
