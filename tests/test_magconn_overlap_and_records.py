"""connectivity checker holes (exact overlap, pin purposes, shorts / port-less windings / stray metal,
same-name ground labels, real via cuts), exact keep-out contact, legacy EM records on a write-back without nport."""
import copy
import random
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import flux_api
import interface_v1
import magconn
import passive_top
from test_interface_v1 import TECH, fake_nport, interface
from test_keepouts_and_magconn import _gds, nm, rect

HAVE_SHAPELY = magconn.engine() == 'shapely'
ENGINES = ['flux-exact'] + (['shapely'] if HAVE_SHAPELY else [])
MAP = {('M9', 'drawing'): (169, 2), ('M9', 'pin'): (179, 0), ('M8', 'drawing'): (168, 1), ('M8', 'pin'): (178, 0),
       ('VIA8', 'drawing'): (188, 1)}
U_SHAPE = [[0, 0], [4, 0], [4, 4], [3, 4], [3, 1], [1, 1], [1, 4], [0, 4]]          # 10 um^2, notch [1,3]x[1,4]


def poly(net, points, layer='M9', part='body'):
    return dict(layer=layer, net=net, part=part, points=points)


def port(name, net, box, layer='M9', role='signal'):
    return dict(name=name, net=net, layer=layer, role=role, bbox=box)


def run_gds(test, geometry, cells, ok, method):
    spec = magconn.gds_spec(geometry, MAP)
    with tempfile.TemporaryDirectory(prefix='magconn-') as tmp:
        path = Path(tmp) / 'case.gds'
        path.write_bytes(_gds(cells))
        report = magconn.check_gds(path, spec, method=method, top='TOP')
    test.assertEqual(report['ok'], ok, report['problems'])
    return report


class ExactOverlapTests(unittest.TestCase):
    """P1-1: the slab decomposition is exact and order independent; differential fuzz against shapely."""
    def test_concave_pieces_and_island(self):
        pieces = magconn.trapezoids(U_SHAPE)
        self.assertAlmostEqual(sum(abs(magconn.area(q)) for q in pieces), 10.0, places=9)
        island = rect(1.5, 2, 2.5, 3)
        self.assertEqual(magconn.overlap_area(U_SHAPE, island), 0.0)
        for order in ([('M9', U_SHAPE), ('M9', island)], [('M9', island), ('M9', U_SHAPE)]):
            comp, _ = magconn.exact_components(nm(order), [])
            self.assertNotEqual(comp[0], comp[1])

    def test_island_in_notch_fails_the_check(self):
        geometry = dict(polygons=[poly('W', U_SHAPE), poly('W', rect(1.5, 2, 2.5, 3))], vias=[],
                        ports=[port('A', 'W', [[0, 0], [1, 1]])])
        for method in ENGINES:
            with self.subTest(method=method):
                self.assertFalse(magconn.check_geometry(geometry, method=method)['ok'])

    @unittest.skipUnless(HAVE_SHAPELY, 'shapely not installed')
    def test_fuzz_against_shapely(self):
        from shapely.geometry import Polygon, box
        from shapely.ops import unary_union
        rng = random.Random(4860)

        def random_polygon():
            while True:
                parts = []
                for _ in range(rng.randint(2, 5)):
                    x, y = rng.randint(0, 16) * 0.5, rng.randint(0, 16) * 0.5
                    parts.append(box(x, y, x + rng.randint(1, 8) * 0.5, y + rng.randint(1, 8) * 0.5))
                if rng.random() < 0.4:                              # a 45-degree piece
                    x, y, d = rng.randint(0, 12) * 0.5, rng.randint(0, 12) * 0.5, rng.randint(2, 6) * 0.5
                    parts.append(Polygon([(x, y), (x + d, y), (x + d, y + d)]))
                shape = unary_union(parts)
                if shape.geom_type == 'Polygon' and not shape.interiors:
                    return [list(p) for p in shape.exterior.coords[:-1]]
        for _ in range(150):
            a, b = random_polygon(), random_polygon()
            expected = Polygon(a).intersection(Polygon(b)).area
            self.assertAlmostEqual(magconn.overlap_area(a, b), expected, places=6)
            self.assertAlmostEqual(sum(abs(magconn.area(q)) for q in magconn.trapezoids(a)), Polygon(a).area, places=6)
        for _ in range(60):
            metals = [('M9', random_polygon()) for _ in range(rng.randint(2, 5))]
            exact, _ = magconn.exact_components(nm(metals), [])
            shapely_, _ = magconn.shapely_components(nm(metals), [])
            canon = lambda comp: sorted(sorted(i for i in range(len(comp)) if comp[i] == c) for c in set(comp))
            self.assertEqual(canon(exact), canon(shapely_), metals)
            rev = list(reversed(metals))
            back, _ = magconn.exact_components(nm(rev), [])
            self.assertEqual(len(set(back)), len(set(exact)))


class ConductorLayerTests(unittest.TestCase):
    """P1-2: a pin-purpose shape (179/0) never bridges conductors (169/2)."""
    def test_pin_purpose_does_not_conduct(self):
        geometry = dict(polygons=[poly('W', rect(0, 0, 4, 2)), poly('W', rect(6, 0, 10, 2))], vias=[],
                        ports=[port('A', 'W', [[0, 0], [2, 2]]), port('B', 'W', [[8, 0], [10, 2]])])
        bridged = dict(TOP=dict(polys=[(169, 2, rect(0, 0, 4, 2)), (169, 2, rect(6, 0, 10, 2)), (179, 0, rect(3, 0, 7, 2))],
                                texts=[(179, 0, 'A', (1, 1)), (179, 0, 'B', (9, 1))]))
        joined = copy.deepcopy(bridged)
        joined['TOP']['polys'].append((169, 2, rect(3, 0, 7, 2)))
        geometry_joined = copy.deepcopy(geometry)
        geometry_joined['polygons'].append(poly('W', rect(3, 0, 7, 2)))
        for method in ENGINES:
            with self.subTest(method=method):
                report = run_gds(self, geometry, bridged, False, method)
                self.assertEqual(report['nets']['W']['components'], 2)
                run_gds(self, geometry_joined, joined, True, method)


class WindingCoverageTests(unittest.TestCase):
    """P1-3: shorts between windings, port-less windings, conductors of no net."""
    def setUp(self):
        self.geometry = dict(polygons=[poly('P', rect(0, 0, 10, 2)), poly('S', rect(0, 5, 10, 7))], vias=[],
                             ports=[port('A', 'P', [[0, 0], [2, 2]])])
        self.cells = dict(TOP=dict(polys=[(169, 2, rect(0, 0, 10, 2)), (169, 2, rect(0, 5, 10, 7))], texts=[(179, 0, 'A', (1, 1))]))

    def test_clean(self):
        for method in ENGINES:
            with self.subTest(method=method):
                report = run_gds(self, self.geometry, self.cells, True, method)
                self.assertEqual(report['windings'], ['P', 'S'])

    def test_short(self):
        cells = copy.deepcopy(self.cells)
        cells['TOP']['polys'].append((169, 2, rect(4, 1, 5, 6)))
        for method in ENGINES:
            with self.subTest(method=method):
                report = run_gds(self, self.geometry, cells, False, method)
                self.assertTrue(any(p.startswith('short: P + S') for p in report['problems']), report['problems'])

    def test_portless_winding_open(self):
        geometry = copy.deepcopy(self.geometry)
        geometry['polygons'] = [poly('P', rect(0, 0, 10, 2)), poly('S', rect(0, 5, 4, 7)), poly('S', rect(4, 5, 10, 7))]
        cells = copy.deepcopy(self.cells)
        cells['TOP']['polys'] = [(169, 2, rect(0, 0, 10, 2)), (169, 2, rect(0, 5, 4, 7)), (169, 2, rect(4.5, 5, 10, 7))]
        for method in ENGINES:
            with self.subTest(method=method):
                report = run_gds(self, geometry, cells, False, method)
                self.assertEqual(report['nets']['S']['components'], 2)

    def test_stray_conductor(self):
        cells = copy.deepcopy(self.cells)
        cells['TOP']['polys'].append((169, 2, rect(20, 0, 22, 2)))
        for method in ENGINES:
            with self.subTest(method=method):
                report = run_gds(self, self.geometry, cells, False, method)
                self.assertTrue(any('belong to no winding' in p for p in report['problems']), report['problems'])

    def test_geometry_short(self):
        geometry = copy.deepcopy(self.geometry)
        geometry['polygons'].append(poly('S', rect(4, 1, 5, 6)))
        self.assertFalse(magconn.check_geometry(geometry)['ok'])


class SharedGroundLabelTests(unittest.TestCase):
    """P2-4: local returns -- GND and VDD rings on one metal, both labelled GND_RING: accepted with a warning."""
    def test_same_name_on_two_rings(self):
        geometry = dict(polygons=[poly('W', rect(0, 0, 4, 2)), poly('GND', rect(-20, -20, -18, 20), part='ring'),
                                  poly('VDD', rect(18, -20, 20, 20), part='ring')], vias=[],
                        ports=[port('A', 'W', [[0, 0], [2, 2]]), port('GND_RING', 'GND', [[-20, 0], [-18, 2]], role='gnd'),
                               port('GND_RING', 'VDD', [[18, 0], [20, 2]], role='vdd_ac_ground')])
        cells = dict(TOP=dict(polys=[(169, 2, rect(0, 0, 4, 2)), (169, 2, rect(-20, -20, -18, 20)), (169, 2, rect(18, -20, 20, 20))],
                              texts=[(179, 0, 'A', (1, 1)), (179, 0, 'GND_RING', (-19, 1)), (179, 0, 'GND_RING', (19, 1))]))
        for method in ENGINES:
            with self.subTest(method=method):
                report = run_gds(self, geometry, cells, True, method)
                self.assertTrue(report['warnings'])
        moved = copy.deepcopy(cells)
        moved['TOP']['texts'][2] = (179, 0, 'GND_RING', (10, 10))                 # a label on no conductor
        for method in ENGINES:
            with self.subTest(method=method, case='off conductor'):
                run_gds(self, geometry, moved, False, method)


class RealViaCutTests(unittest.TestCase):
    """P2-5: the assembly check uses the real cut array and each side's own enclosure, not the via bbox."""
    def via(self, lower_enclosure):
        return dict(lower='M8', upper='M9', cut_layer='VIA8', net='W', origin=[5.0, 5.0], rows=2, columns=2,
                    cut_size=[0.36, 0.36], cut_spacing=[0.54, 0.54], lower_enclosure=[lower_enclosure] * 2,
                    upper_enclosure=[0.6, 0.6], bbox=[[3.94, 3.94], [6.06, 6.06]])

    def test_asymmetric_enclosure(self):
        # Upper enclosure reaches x = 6.06; the lower one only 5.71 (0.08); an M8 strip from x = 5.81 meets the bbox
        # but not the native lower metal (0.10 um gap).
        strip = poly('W', rect(5.81, 4, 12, 6), layer='M8')
        top = poly('W', rect(0, 4, 6.06, 6))
        for enclosure, ok in ((0.08, False), (0.3, True)):
            with self.subTest(enclosure=enclosure):
                geometry = dict(polygons=[top, strip], vias=[self.via(enclosure)],
                                ports=[port('A', 'W', [[0, 4], [1, 6]]), port('B', 'W', [[11, 4], [12, 6]], layer='M8')])
                self.assertEqual(magconn.check_geometry(geometry)['ok'], ok)

    def test_cut_count(self):
        geometry = dict(polygons=[poly('W', rect(0, 4, 10, 6)), poly('W', rect(0, 4, 10, 6), layer='M8')], vias=[self.via(0.3)],
                        ports=[port('A', 'W', [[0, 4], [1, 6]])])
        report = magconn.check_geometry(geometry)
        self.assertTrue(report['ok'], report['problems'])
        self.assertEqual(report['via_cuts'], 4)


class KeepoutContactTests(unittest.TestCase):
    """P2-6: abutting a keep-out between two landings is found however short the uncovered stretch is."""
    def errors(self, landings):
        keep = dict(layer='M9', bbox=[[0., 0.], [4., 20.]], name='ACTIVE')
        shape = dict(layer='M9', points=rect(4., 0., 8., 20.), instance='TANK', part='legs')
        rules = {l['name']: l for l in TECH['layers']}
        issues, _ = passive_top.check_constraints([], [shape], [], dict(keepouts=[keep], _rules=rules, _landings=landings), .005)
        return [x['code'] for x in issues]

    def test_short_uncovered_stretch(self):
        land = lambda y0, y1: dict(layer='M9', bbox=[[3., y0], [6., y1]])
        self.assertIn('assembly_keepout_spacing', self.errors([land(0., 9.1), land(9.2, 20.)]))
        self.assertIn('assembly_keepout_spacing', self.errors([land(0., 9.995), land(10.0, 20.)]))
        self.assertEqual(self.errors([land(0., 10.), land(10., 20.)]), [])
        self.assertEqual(self.errors([land(0., 20.)]), [])


class LegacyRecordTests(unittest.TestCase):
    """P2-7: a stored EM record without complete section hashes is invalidated by a write-back without nport."""
    def setUp(self):
        self.iface = interface()
        self.iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(self.iface)
        self.out = flux_api.generate_assembly(interface_v1.assembly_from_interface(self.iface), TECH)
        self.assertTrue(self.out['ok'], self.out['errors'])
        self.written = interface_v1.write_passive(self.iface, self.out, fake_nport(self.out, touchstone='a.s7p'))
        self.assertEqual(interface_v1.em_status(self.written), 'current')

    def legacy(self, keep=()):
        stored = copy.deepcopy(self.written)
        stored['passive']['em'].pop('em_dep_hash', None)          # a legacy record has neither
        sections = stored['passive']['em'].pop('interface_sections')
        if keep:
            stored['passive']['em']['interface_sections'] = {k: sections[k] for k in keep}
        return interface_v1.write_passive(stored, self.out)

    def test_invalidated(self):
        for keep in ((), ('top_assembly',), ('active',)):
            with self.subTest(keep=keep):
                rewritten = self.legacy(keep)
                self.assertEqual(rewritten['passive']['em']['assembly_hash'], 'invalidated')
                self.assertEqual(interface_v1.em_status(rewritten), 'stale')

    def test_complete_record_kept(self):
        rewritten = interface_v1.write_passive(self.written, self.out)
        self.assertEqual(interface_v1.em_status(rewritten), 'current')


if __name__ == '__main__':
    unittest.main()
