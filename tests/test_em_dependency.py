"""EM staleness by the EM dependency only (scheme b): EM_DEP_FIELDS / em_dependency_hash."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import flux_api
import interface_v1
from test_interface_v1 import TECH, fake_nport, interface

INSIDE = {'layer': 'M9', 'bbox': [[100.0, 40.0], [102.0, 42.0]], 'name': 'CT_MAIN M9 near the tank'}
OUTSIDE = {'layer': 'M3', 'bbox': [[-300.0, -300.0], [-290.0, -290.0]], 'name': 'CT_MAIN decap M3'}
# Passive_TOP sits at (100, 50): the tank legs run down at x 85 / 115 from y -28 to -141 (TOP frame).
LEG_M3 = {'layer': 'M3', 'bbox': [[80.0, -120.0], [90.0, -110.0]], 'name': 'CT_MAIN M3 under leg L1'}
COIL_M1 = {'layer': 'M1', 'bbox': [[161.5, 45.0], [162.5, 46.0]], 'name': 'CT_MAIN M1 under the coil'}   # 1.5 um beside the PGS (M1 margin)


class EmDependencyTests(unittest.TestCase):
    def setUp(self):
        iface = interface()
        iface['active']['keepouts'] = [copy.deepcopy(INSIDE), copy.deepcopy(OUTSIDE)]
        iface['active']['hcells'] = ['CT_MAIN', 'DECAP0']
        iface['active']['decap'] = dict(cells=['DECAP0'], area_um2=120.0)
        iface['active']['keepouts'] += [copy.deepcopy(LEG_M3), copy.deepcopy(COIL_M1)]
        iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(iface)
        tank = copy.deepcopy(next(m for m in iface['passive']['magnets'] if m['name'] == 'IND_TANK')['design'])
        tank['parameters'].update(pgs_enabled=True, pgs_extent=60)          # PGS on M1 under the coil only
        self.out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface, designs={'IND_TANK': tank}), TECH)
        self.assertTrue(self.out['ok'], self.out['errors'])
        self.assertTrue(self.out['em_dep_hash'])
        self.written = interface_v1.write_passive(iface, self.out, fake_nport(self.out))
        self.assertEqual(self.written['passive']['em']['em_dep_hash'], self.out['em_dep_hash'])
        self.assertEqual(interface_v1.em_status(self.written), 'current')
        # the same hash from the written interface alone (no assembly)
        self.assertEqual(interface_v1.em_dependency_hash(self.written), self.out['em_dep_hash'])

    def status(self, change):
        changed = copy.deepcopy(self.written)
        change(changed)
        changed['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(changed)
        return interface_v1.em_status(changed), changed

    def test_outside_the_dependency_stays_current(self):
        def decap(d):
            d['active']['decap']['area_um2'] = 400.0
        def hcells(d):
            d['active']['hcells'].append('DECAP1')
        def far_keepout(d):
            d['active']['keepouts'][1]['bbox'][0][0] -= 5.0
            d['active']['keepouts'].append({'layer': 'M1', 'bbox': [[-400.0, 500.0], [-390.0, 510.0]], 'name': 'new far'})
        def leg_m3(d):
            # under a leg, but no Passive metal on M3 there (no PGS under the legs): not an EM dependency
            d['active']['keepouts'][2]['bbox'][1][1] += 3.0
        for name, change in dict(decap=decap, hcells=hcells, far_keepout=far_keepout, leg_m3=leg_m3).items():
            with self.subTest(change=name):
                status, changed = self.status(change)
                self.assertEqual(status, 'current')
                hints = interface_v1.em_hints(changed)
                self.assertIn('active', hints['changed_sections'])
                self.assertTrue(hints['hints'])
                # a write-back without nport keeps the record
                again = interface_v1.write_passive(changed, self.out)
                self.assertEqual(interface_v1.em_status(again), 'current')

    def test_dependency_changes_are_stale(self):
        def point(d):
            d['active']['connection_points'][0]['at'][1] -= 4.0
        def keepout(d):
            d['active']['keepouts'][0]['bbox'][1][0] += 1.0
        def coil_m1(d):
            d['active']['keepouts'][3]['bbox'][1][0] += 1.0                   # M1 under the coil: the PGS is there
        def ring(d):
            d['top_assembly']['gnd_ring']['width'] = d['top_assembly']['gnd_ring'].get('width', 10) + 2
        def pgs(d):
            d['top_assembly']['pgs_ground'] = dict(layer='M2', pins=[[[110.0, 60.0], [112.0, 62.0]]])
        for name, change in dict(point=point, keepout=keepout, coil_m1=coil_m1, ring=ring, pgs_ground=pgs).items():
            with self.subTest(change=name):
                status, _changed = self.status(change)
                self.assertEqual(status, 'stale')

    def test_margin_is_part_of_the_hash(self):
        dep = interface_v1.em_dependency(self.written)
        self.assertEqual(dep['keepout_margin_um'].get('M9'), interface_v1.EM_DEP_KEEPOUT_MARGIN_UM.get('M9'))
        self.assertEqual(dep['keepout_margin_um']['default'], interface_v1.EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM)
        self.assertEqual(sorted(k['name'] for k in dep['active']['keepouts']), sorted([INSIDE['name'], COIL_M1['name']]))
        layers = {m['name']: m['layer_bounds'] for m in self.written['passive']['magnets']}
        self.assertIn('M1', layers['IND_TANK'])
        self.assertNotIn('M3', layers['IND_TANK'])
        old = dict(interface_v1.EM_DEP_KEEPOUT_MARGIN_UM)
        try:
            interface_v1.EM_DEP_KEEPOUT_MARGIN_UM['M9'] = 2.5
            self.assertEqual(interface_v1.em_status(self.written), 'stale')
        finally:
            interface_v1.EM_DEP_KEEPOUT_MARGIN_UM.clear()
            interface_v1.EM_DEP_KEEPOUT_MARGIN_UM.update(old)
        self.assertEqual(interface_v1.em_status(self.written), 'current')

    def test_margin_boundary(self):
        """A keep-out exactly the layer margin away from the projection counts; farther does not."""
        regions = interface_v1._em_regions(self.written)
        (x0, y0), (x1, y1) = regions[0][1]['M9']                           # the tank's M9 metal
        m = interface_v1.EM_DEP_KEEPOUT_MARGIN_UM.get('M9', interface_v1.EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM)
        d = copy.deepcopy(self.written)
        d['active']['keepouts'] = [{'layer': 'M9', 'bbox': [[x1 + m, y0], [x1 + m + 1, y0 + 1]], 'name': 'edge'}]
        self.assertEqual(len(interface_v1.em_dependency(d)['active']['keepouts']), 1)
        d['active']['keepouts'][0]['bbox'] = [[x1 + m + 0.005, y0], [x1 + m + 1, y0 + 1]]
        self.assertEqual(len(interface_v1.em_dependency(d)['active']['keepouts']), 0)

    def test_legacy_record_uses_sections(self):
        legacy = copy.deepcopy(self.written)
        legacy['passive']['em'].pop('em_dep_hash')
        def decap(d):
            d['active']['decap']['area_um2'] = 400.0
        changed = copy.deepcopy(legacy)
        decap(changed)
        self.assertEqual(interface_v1.em_status(legacy), 'current')
        self.assertEqual(interface_v1.em_status(changed), 'stale')


class CrossRepoImportTests(unittest.TestCase):
    """A layout generator can import the Flux side without Tk / GUI."""
    def test_flux_functions_without_tk(self):
        code = ('import sys; sys.path.insert(0, %r); import interface_v1; '
                'assert callable(interface_v1.em_dependency_hash) and interface_v1.EM_DEP_FIELDS; '
                'assert interface_v1.EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM > 0; '
                'bad = [m for m in sys.modules if m.split(".")[0] in ("tkinter", "_tkinter", "matplotlib")]; '
                'assert not bad, bad; print("ok")' % str(ROOT))
        done = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), 'ok')


if __name__ == '__main__':
    unittest.main()


class ReviewTests(unittest.TestCase):
    """placement / order, PGS fallbacks, read paths covered, corner / grid keep-outs, ring openings, write-back."""
    def setUp(self):
        iface = interface()
        iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(iface)
        self.iface = iface
        self.out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertTrue(self.out['ok'], self.out['errors'])
        self.nport = fake_nport(self.out)
        self.written = interface_v1.write_passive(iface, self.out, self.nport)
        self.assertEqual(interface_v1.em_status(self.written), 'current')

    def test_placement_and_order(self):
        moved = copy.deepcopy(self.written)
        moved['passive']['magnets'][1]['origin'][0] += 5.0
        self.assertEqual(interface_v1.em_status(moved), 'stale')
        swapped = copy.deepcopy(self.written)
        swapped['passive']['magnets'] = swapped['passive']['magnets'][::-1]
        self.assertEqual(interface_v1.em_status(swapped), 'stale')

    def test_pgs_fallbacks(self):
        point = copy.deepcopy(self.written)
        point['top_assembly']['connection_points'] = [dict(name='PGS_GND', layer='M2', bbox=[[110.0, 60.0], [112.0, 62.0]])]
        base = interface_v1.em_dependency_hash(point)
        point['top_assembly']['connection_points'][0]['bbox'][0][0] += 2.0
        self.assertNotEqual(interface_v1.em_dependency_hash(point), base)
        strip = copy.deepcopy(self.written)
        strip['top_assembly']['vss_landing'] = dict(landing_strip_um=10.0)
        base = interface_v1.em_dependency_hash(strip)
        strip['top_assembly']['vss_landing']['landing_strip_um'] = 15.0
        self.assertNotEqual(interface_v1.em_dependency_hash(strip), base)
        other = copy.deepcopy(strip)
        other['top_assembly']['connection_points'] = [dict(name='SOMETHING_ELSE', layer='M9', bbox=[[0, 0], [1, 1]])]
        self.assertEqual(interface_v1.em_dependency_hash(other), interface_v1.em_dependency_hash(strip))

    def test_read_paths_are_covered(self):
        """Every interface path assembly_from_interface reads is in EM_DEP_PATHS or EM_DEP_EXEMPT."""
        seen = set()

        class TD(dict):
            def __init__(self, data, path):
                super().__init__(data)
                self.path = path

            def _key(self, k):
                return (self.path + '.' if self.path else '') + str(k)

            def __getitem__(self, k):
                seen.add(self._key(k))
                return wrap(dict.__getitem__(self, k), self._key(k))

            def get(self, k, d=None):
                seen.add(self._key(k))
                return wrap(dict.__getitem__(self, k), self._key(k)) if k in self else d

            def items(self):
                for k in dict.keys(self):
                    yield k, self[k]

            def values(self):
                for _k, v in self.items():
                    yield v

        class TL(list):
            def __init__(self, data, path):
                super().__init__(data)
                self.path = path

            def __getitem__(self, i):
                return wrap(list.__getitem__(self, i), self.path)

            def __iter__(self):
                for v in list.__iter__(self):
                    yield wrap(v, self.path)

        def wrap(v, p):
            if isinstance(v, dict) and not isinstance(v, TD):
                return TD(v, p)
            if isinstance(v, list) and not isinstance(v, TL):
                return TL(v, p)
            return v
        variants = []
        base = copy.deepcopy(self.iface)
        base['passive'] = copy.deepcopy(self.written['passive'])
        variants.append(base)
        fallback = copy.deepcopy(base)
        fallback['top_assembly'].pop('pgs_ground', None)
        fallback['top_assembly']['connection_points'] = [dict(name='PGS_GND', layer='M2', bbox=[[110.0, 60.0], [112.0, 62.0]])]
        variants.append(fallback)
        strip = copy.deepcopy(base)
        strip['top_assembly'].pop('pgs_ground', None)
        strip['top_assembly']['vss_landing'] = dict(landing_strip_um=10.0)
        variants.append(strip)
        roles = copy.deepcopy(base)           # top-level layer_rules (values of its own)
        roles['layer_rules'] = dict(pdk='demo', uses=dict(leg_layers='M9', ground_route='M2'),
                                    leg_keepout_below=['M%d' % k for k in range(1, 8)])
        variants.append(roles)
        original = (interface_v1.present_sections, interface_v1.em_dependency_source)
        interface_v1.present_sections = lambda f: {}          # bookkeeping copies, not inputs
        interface_v1.em_dependency_source = lambda f: {}
        try:
            for variant in variants:
                interface_v1.assembly_from_interface(wrap(variant, ''))
        finally:
            interface_v1.present_sections, interface_v1.em_dependency_source = original
        allowed = interface_v1.EM_DEP_PATHS + interface_v1.EM_DEP_EXEMPT + interface_v1.EM_DEP_BY_VALUE
        uncovered = sorted(p for p in seen if p not in ('active', 'top_assembly', 'passive')
                           and not any(p == a or p.startswith(a + '.') for a in allowed))
        self.assertEqual(uncovered, [])
        self.assertIn('top_assembly.vss_landing', seen)
        self.assertIn('top_assembly.connection_points', seen)
        self.assertIn('layer_rules', seen)

    def test_keepout_corners_and_grid(self):
        d = copy.deepcopy(self.written)
        d['active']['keepouts'] = [{'layer': 'M9', 'bbox': [[102.0, 42.0], [100.0, 40.0]], 'name': 'reversed corners'}]
        self.assertEqual(len(interface_v1.em_dependency(d)['active']['keepouts']), 1)
        self.assertTrue(interface_v1._meets([[87.4, 0.0], [88.0, 1.0]], [[0.0, 0.0], [85.9, 1.0]], 1.5))    # exactly 1.5
        self.assertFalse(interface_v1._meets([[87.405, 0.0], [88.0, 1.0]], [[0.0, 0.0], [85.9, 1.0]], 1.5))

    def test_ring_openings(self):
        d = copy.deepcopy(self.written)
        # GND ring outer [[-70, -210], [270, 430]], width 10, M9 (TOP frame): an opening in its top side
        d['top_assembly']['gnd_ring']['openings'] = [dict(cut=[80.0, 415.0, 120.0, 435.0])]
        base = interface_v1.em_dependency_hash(d)
        inside = copy.deepcopy(d)
        inside['active']['keepouts'] = [{'layer': 'M9', 'bbox': [[95.0, 421.0], [105.0, 424.0]], 'name': 'in the opening'}]
        self.assertEqual(interface_v1.em_dependency_hash(inside), base)
        on_ring = copy.deepcopy(d)
        on_ring['active']['keepouts'] = [{'layer': 'M9', 'bbox': [[20.0, 421.0], [30.0, 424.0]], 'name': 'on the ring'}]
        self.assertNotEqual(interface_v1.em_dependency_hash(on_ring), base)

    def test_write_back_by_dependency(self):
        changed = copy.deepcopy(self.iface)
        changed['active']['keepouts'] = [{'layer': 'M3', 'bbox': [[-300.0, -300.0], [-290.0, -290.0]], 'name': 'far'}]
        changed['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(changed)
        written = interface_v1.write_passive(changed, self.out, self.nport)        # assembly_inputs_hash differs: reference
        self.assertEqual(interface_v1.em_status(written), 'current')
        bare = dict(self.nport)
        bare.pop('interface_sections')
        written = interface_v1.write_passive(self.iface, self.out, bare)
        self.assertEqual(interface_v1.em_status(written), 'current')
        moved = copy.deepcopy(self.iface)
        moved['active']['connection_points'][0]['at'][1] -= 4.0
        with self.assertRaises(ValueError):
            interface_v1.write_passive(moved, self.out, self.nport)
