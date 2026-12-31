"""the whole conductor stack takes part, the caller's top cell, any two nets on one conductor are a short,
45-degree shared edges on the 5 nm grid (one rule for both engines), corner labels independent of shape order,
label LPPs of the stream map."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import magconn
import passive_top
from test_interface_v1 import TECH
from test_keepouts_and_magconn import _gds, nm, rect

ENGINES = ['flux-exact'] + (['shapely'] if magconn.engine() == 'shapely' else [])
MAP = {('M9', 'drawing'): (125, 2), ('M9', 'pin'): (168, 0), ('M8', 'drawing'): (118, 1), ('M8', 'pin'): (165, 0),
       ('VIA8', 'drawing'): (138, 1), ('VIA8', 'pin'): (171, 3), ('M7', 'drawing'): (119, 0), ('VIA7', 'drawing'): (136, 1),
       ('AP', 'drawing'): (140, 0), ('RV', 'drawing'): (141, 0)}
# The stack's vias under the cut names MAP draws (the fictional stacks call them CUTn).
STACK = magconn.conductor_stack(dict(TECH, vias=[dict(v, cut_layer='RV' if v['upper'] == 'AP' else 'VIA' + v['lower'][1:])
                                             for v in TECH['vias']]))


def poly(net, points, layer='M9', part='body'):
    return dict(layer=layer, net=net, part=part, points=points)


def port(name, net, box, layer='M9', role='signal'):
    return dict(name=name, net=net, layer=layer, role=role, bbox=box)


def check(geometry, cells, method, top='TOP', mapping=MAP, stack=STACK, shared=None):
    spec = magconn.gds_spec(geometry, mapping, stack, shared)
    with tempfile.TemporaryDirectory(prefix='magconn-') as tmp:
        os.chmod(tmp, 0o755)
        path = Path(tmp) / 'case.gds'
        path.write_bytes(_gds(cells))
        os.chmod(path, 0o644)                      # readable by a demoted child under umask 077
        return magconn.check_gds(path, spec, method=method, top=top)


TWO = dict(polygons=[poly('P', rect(0, 0, 10, 2)), poly('S', rect(0, 5, 10, 7))], vias=[],
           ports=[port('A', 'P', [[0, 0], [2, 2]]), port('B', 'S', [[0, 5], [2, 7]])])
TWO_CELLS = dict(TOP=dict(polys=[(125, 2, rect(0, 0, 10, 2)), (125, 2, rect(0, 5, 10, 7))],
                          texts=[(168, 0, 'A', (1, 1)), (168, 0, 'B', (1, 6))]))


class StackTests(unittest.TestCase):
    """P1-1: M8 / VIA8 in the GDS take part although the expected geometry is M9 only."""
    def test_cross_layer_short(self):
        cells = copy.deepcopy(TWO_CELLS)
        cells['TOP']['polys'] += [(118, 1, rect(4, 0, 6, 7)), (138, 1, rect(4.8, 0.8, 5.2, 1.2)), (138, 1, rect(4.8, 5.8, 5.2, 6.2))]
        for method in ENGINES:
            with self.subTest(method=method):
                self.assertTrue(check(TWO, TWO_CELLS, method)['ok'])
                report = check(TWO, cells, method)
                self.assertFalse(report['ok'])
                self.assertIn('short: P + S are one conductor', report['problems'])
                self.assertEqual(report['stack_source'], 'technology')

    def test_unclassified_layer(self):
        cells = copy.deepcopy(TWO_CELLS)
        cells['TOP']['polys'].append((99, 0, rect(20, 0, 22, 2)))
        for method in ENGINES:
            with self.subTest(method=method):
                report = check(TWO, cells, method)
                self.assertFalse(report['ok'])
                self.assertEqual(report['unknown_lpps'], [[99, 0]])


class TopCellTests(unittest.TestCase):
    """P1-2: the caller's top cell, never the largest one."""
    def test_named_top(self):
        broken = dict(polys=[(125, 2, rect(0, 0, 4, 2)), (125, 2, rect(6, 0, 10, 2)), (125, 2, rect(0, 5, 10, 7))],
                      texts=[(168, 0, 'A', (1, 1)), (168, 0, 'B', (1, 6))])
        other = dict(polys=TWO_CELLS['TOP']['polys'] + [(125, 2, rect(30, 0, 40, 2))] * 3, texts=TWO_CELLS['TOP']['texts'])
        cells = dict(TOP=broken, OTHER=other)
        for method in ENGINES:
            with self.subTest(method=method):
                report = check(TWO, cells, method, top='TOP')
                self.assertFalse(report['ok'])
                self.assertEqual(report['top'], 'TOP')
                with self.assertRaises(ValueError):
                    check(TWO, cells, method, top='MISSING')
        with self.assertRaises(ValueError):
            magconn.check_gds('x.gds', magconn.gds_spec(TWO, MAP, STACK), top=None)


class AnyNetShortTests(unittest.TestCase):
    """P1-3: GND and VDD on one conductor is a short even beside a separate winding; only a declared group may share."""
    def geometry(self, shared=None):
        g = dict(polygons=[poly('P', rect(0, 0, 4, 2)), poly('GND', rect(-20, -20, -18, 20), part='ring'),
                           poly('VDD', rect(18, -20, 20, 20), part='ring')], vias=[],
                 ports=[port('A', 'P', [[0, 0], [2, 2]]), port('GND_RING', 'GND', [[-20, 0], [-18, 2]], role='gnd'),
                        port('VDD_RING', 'VDD', [[18, 0], [20, 2]], role='vdd_ac_ground')], metrics={})
        if shared:
            g['metrics']['shared_nets'] = shared
        return g

    def test_ground_short(self):
        cells = dict(TOP=dict(polys=[(125, 2, rect(0, 0, 4, 2)), (125, 2, rect(-20, -20, -18, 20)), (125, 2, rect(18, -20, 20, 20)),
                                     (125, 2, rect(-18, 18, 18, 20))],
                              texts=[(168, 0, 'A', (1, 1)), (168, 0, 'GND_RING', (-19, 1)), (168, 0, 'VDD_RING', (19, 1))]))
        for method in ENGINES:
            with self.subTest(method=method):
                report = check(self.geometry(), cells, method)
                self.assertIn('short: GND + VDD are one conductor', report['problems'])
                # geometry.metrics.shared_nets is not a source; only the validated declaration is
                self.assertFalse(check(self.geometry(shared=[['GND', 'VDD']]), cells, method)['ok'])
                allowed = check(self.geometry(), cells, method, shared=[['GND', 'VDD']])
                self.assertTrue(allowed['ok'], allowed['problems'])
                self.assertTrue(any('declared shared ground conductor' in w for w in allowed['warnings']))

    def test_assembly_geometry_short(self):
        g = self.geometry()
        g['polygons'].append(poly('GND', rect(-18, 18, 18, 20), part='ring'))
        self.assertIn('short: GND + VDD are one conductor', magconn.check_geometry(g)['problems'])


class DiagonalEdgeTests(unittest.TestCase):
    """P2-4: a 45-degree edge shared on the 5 nm grid joins in both engines (>= one grid step), a vertex does not."""
    def test_shared_diagonal(self):
        a = [[0, 0], [1.1, 0], [1.1, 1.1]]
        b = [[0, 0], [1.1, 1.1], [0, 1.1]]
        half = [[0.55, 0.55], [1.1, 1.1], [0, 1.1]]          # shares only part of the diagonal (0.778 um)
        tip = [[1.1, 1.1], [2.2, 1.1], [2.2, 2.2]]           # vertex only
        for method in ENGINES:
            run = magconn.shapely_components if method == 'shapely' else magconn.exact_components
            with self.subTest(method=method):
                self.assertEqual(len(set(run(nm([('M9', a), ('M9', b)]), [])[0])), 1)
                self.assertEqual(len(set(run(nm([('M9', a), ('M9', half)]), [])[0])), 1)
                self.assertEqual(len(set(run(nm([('M9', a), ('M9', tip)]), [])[0])), 2)

    def test_engines_agree_on_export(self):
        geometry = dict(polygons=[poly('P', [[0, 0], [1.105, 0], [1.105, 1.105]]), poly('P', [[0, 0], [1.105, 1.105], [0, 1.105]])],
                        vias=[], ports=[port('A', 'P', [[0.9, 0.1], [1.0, 0.2]])])
        cells = dict(TOP=dict(polys=[(125, 2, geometry['polygons'][0]['points']), (125, 2, geometry['polygons'][1]['points'])],
                              texts=[(168, 0, 'A', (0.95, 0.15))]))
        results = {method: check(geometry, cells, method)['ok'] for method in ENGINES}
        self.assertEqual(set(results.values()), {True}, results)


class CornerLabelTests(unittest.TestCase):
    """P2-5: a label on the common corner of two conductors: ambiguous for two nets, fine for one, in any order."""
    def test_corner(self):
        for nets, ok in ((('P', 'S'), False), (('P', 'P'), True)):
            geometry = dict(polygons=[poly(nets[0], rect(0, 0, 2, 2)), poly(nets[1], rect(2, 2, 4, 4))], vias=[],
                            ports=[port('A', 'P', [[1.9, 1.9], [2.1, 2.1]])] + ([port('B', 'S', [[3, 3], [4, 4]])] if nets[1] == 'S' else []))
            shapes = [(125, 2, rect(0, 0, 2, 2)), (125, 2, rect(2, 2, 4, 4))]
            texts = [(168, 0, 'A', (2, 2))] + ([(168, 0, 'B', (3.5, 3.5))] if nets[1] == 'S' else [])
            for order in (shapes, shapes[::-1]):
                for method in ENGINES:
                    with self.subTest(nets=nets, order=order[0][2][0], method=method):
                        report = check(geometry, dict(TOP=dict(polys=order, texts=texts)), method)
                        if nets == ('P', 'P'):
                            # two separate pieces of one net: that winding is open, but the label itself is fine
                            self.assertFalse(any('ambiguous' in p for p in report['problems']))
                        else:
                            self.assertTrue(any('ambiguous' in p for p in report['problems']), report['problems'])


class LabelPurposeTests(unittest.TestCase):
    """P2-6: a separately mapped label LPP (and any pin / label purpose) carries pin names."""
    def test_label_lpp(self):
        mapping = dict(MAP)
        mapping[('M9', 'label')] = (170, 0)
        geometry = dict(polygons=[poly('P', rect(0, 0, 10, 2))], vias=[], ports=[port('A', 'P', [[0, 0], [2, 2]])])
        cells = dict(TOP=dict(polys=[(125, 2, rect(0, 0, 10, 2))], texts=[(170, 0, 'A', (1, 1))]))
        spec = magconn.gds_spec(geometry, mapping, STACK)
        self.assertIn([170, 0], spec['pins']['M9'])
        self.assertIn([168, 0], spec['pins']['M9'])
        for method in ENGINES:
            with self.subTest(method=method):
                report = check(geometry, cells, method, mapping=mapping)
                self.assertTrue(report['ok'], report['problems'])


if __name__ == '__main__':
    unittest.main()


class NonElectricalLayerTests(unittest.TestCase):
    """a mapped non-electrical LPP (prBoundary 108/0, text 127/0) is ignored and listed; an unmapped one
    is an error."""
    def test_boundary_and_text(self):
        mapping = dict(MAP)
        mapping[('prBoundary', 'drawing')] = (108, 0)
        mapping[('text', 'drawing')] = (127, 0)
        cells = copy.deepcopy(TWO_CELLS)
        cells['TOP']['polys'] += [(108, 0, rect(-5, -5, 15, 12)), (127, 0, rect(20, 0, 22, 2))]
        for method in ENGINES:
            with self.subTest(method=method):
                report = check(TWO, cells, method, mapping=mapping)
                self.assertTrue(report['ok'], report['problems'])
                self.assertEqual(report['ignored_lpps'], [[108, 0], [127, 0]])
                self.assertTrue(any('non-electrical' in w for w in report['warnings']))
                unmapped = copy.deepcopy(cells)
                unmapped['TOP']['polys'].append((99, 0, rect(30, 0, 32, 2)))
                report = check(TWO, unmapped, method, mapping=mapping)
                self.assertFalse(report['ok'])
                self.assertEqual(report['unknown_lpps'], [[99, 0]])


class SharedConductorTests(unittest.TestCase):
    """shared ground conductors only from a strictly validated declaration, ground nets only, warned."""
    GEOMETRY = dict(polygons=[poly('P', rect(0, 0, 4, 2)), poly('GND', rect(-20, -20, -18, 20), part='ring'),
                              poly('VDD', rect(18, -20, 20, 20), part='ring')], vias=[],
                    ports=[port('A', 'P', [[0, 0], [2, 2]])])

    def test_validation(self):
        ok = magconn.validate_shared([['VDD', 'GND']], self.GEOMETRY)
        self.assertEqual(ok, [['GND', 'VDD']])
        for bad in (['GNDVDD'], [['GND']], [['GND', 'GND']], [['GND', 'NOPE']], [['P', 'GND']], 'GND', {'a': 1}, [[1, 2]]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    magconn.validate_shared(bad, self.GEOMETRY)

    def test_geometry_metrics_are_ignored(self):
        g = copy.deepcopy(self.GEOMETRY)
        g['polygons'].append(poly('P', rect(4, 0, 6, 2)))
        g['polygons'].append(poly('VDD', rect(-18, 18, 18, 20), part='ring'))      # GND-VDD bridge
        g['metrics'] = dict(shared_nets=[['GND', 'VDD']])                           # injected: no effect
        self.assertIn('short: GND + VDD are one conductor', magconn.check_geometry(g)['problems'])
        allowed = magconn.check_geometry(g, shared=[['GND', 'VDD']])
        self.assertTrue(allowed['ok'], allowed['problems'])
        self.assertTrue(any('declared shared ground conductor' in w for w in allowed['warnings']))

    def test_spec_tamper_rechecked(self):
        spec = magconn.gds_spec(TWO, MAP, STACK)
        spec['expected']['shared'] = [['P', 'S']]
        cells = copy.deepcopy(TWO_CELLS)
        cells['TOP']['polys'].append((125, 2, rect(4, 1, 5, 6)))
        with tempfile.TemporaryDirectory(prefix='magconn-') as tmp:
            path = Path(tmp) / 'case.gds'
            path.write_bytes(_gds(cells))
            report = magconn.check_gds(path, spec, method='flux-exact', top='TOP')
        self.assertFalse(report['ok'])
        self.assertTrue(any('invalid shared ground conductor group' in p for p in report['problems']))
        with self.assertRaises(ValueError):
            magconn.gds_spec(TWO, MAP, STACK, shared=[['P', 'S']])

    def test_assembly_option(self):
        import flux_api
        design = dict(model='differential_inductor', parameters=dict(turns=2, pgs_enabled=False, ring_enabled=False))
        for value, code in ((['PS'], 'assembly_option'), ([['COIL_L', 'GND_RING']], 'assembly_option')):
            with self.subTest(value=value):
                out = flux_api.generate_assembly(dict(options=dict(shared_ground_conductors=value),
                                                      instances=[dict(name='COIL', design=design)]), TECH)
                self.assertFalse(out['ok'])
                self.assertIn(code, [e['code'] for e in out['errors']])
        plain = flux_api.generate_assembly(dict(instances=[dict(name='COIL', design=design)]), TECH)
        self.assertEqual(passive_top.em_shared(plain['em']), [])
