"""No metal above its largest allowed width in Passive_TOP, and the site's GDS check before the EM solve."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import flux_api
import flux_flow
import passive_top
from test_flux_flow import NATIVE, TECH, Work


class WidthTests(unittest.TestCase):
    def test_shapes(self):
        tech = dict(layers=[dict(name='M2', max_width=12.0), dict(name='M9', max_width=None)])
        rect = lambda w, h: [[0, 0], [w, 0], [w, h], [0, h]]
        shape = lambda points, **kw: dict(dict(layer='M2', points=points, part='legs', instance='L'), **kw)
        bent = [[0, 0], [40, 0], [40, 40], [30, 40], [30, 10], [0, 10]]
        good = [shape(rect(12, 50)), shape(rect(30, 30), layer='M9'), shape(bent, width=10, centerline=[[0, 5], [35, 5], [35, 40]])]
        self.assertEqual(passive_top.check_widths(good, tech), [])
        error, = passive_top.check_widths(good + [shape(rect(18.5, 44), feature='pgs_riser'), shape(rect(14, 44), feature='pgs_riser')], tech)
        self.assertEqual((error['code'], error['layer']), ('assembly_metal_width', 'M2'))
        self.assertIn('18.500', error['message'])

    def test_shield_lead_stays_within_the_rule(self):
        tech = copy.deepcopy(TECH)
        design = dict(model='differential_inductor', parameters=dict(inner_diameter=80, width=8, spacing=3, turns=2, pgs_enabled=True,
                                                                     ring_enabled=False))
        for layer in tech['layers']:
            if layer['name'] == 'M2':
                layer['max_width'] = 12.0
        def lead(width):
            out = flux_api.generate_assembly(dict(schema='flux.assembly.v1', instances=[dict(name='L', design=design, origin=[0, 0],
                                                orientation='R0', pgs_riser=dict(to=[0, 160], layer='M2', width=width))]), tech)
            self.assertTrue(out['ok'], out['errors'])
            return [q['width'] for q in out['geometry']['polygons'] if q.get('feature') == 'pgs_riser']
        self.assertEqual(lead(9.0), [9.0])
        wide, = lead(18.5)
        self.assertTrue(11.9 < wide < 12, wide)


class GdsCheckTests(Work):
    def run_flow(self, code):
        gds = self.dir / 'x.gds'
        gds.write_bytes(b'gds')
        path, _ = self.write_interface()
        script = 'import json,sys;json.dump(dict(args=sys.argv[1:]),open(sys.argv[3]+"/result.json","w"));sys.exit(%d)' % code
        profile = dict(interface=str(path), out_dir=str(self.dir / 'run'), native=NATIVE, emx=dict(mode='solve'),
                       gds_check=dict(command=[sys.executable, '-c', script]))
        build = dict(ok=True, stage='done', oa=dict(), gds=str(gds), cell='PAS', interface=str(path), errors=[], warnings=[])
        solve = dict(ok=False, stage='emx', errors=[dict(code='stopped_here')], warnings=[])
        with mock.patch.object(flux_flow, 'passive_top_build', return_value=build), \
                mock.patch('nport_checks.spectre_problem', return_value=''), \
                mock.patch.object(flux_flow, 'passive_top_emx', return_value=solve) as emx:
            return flux_flow.passive_top_flow(profile), emx.called, gds

    def test_a_failed_check_stops_before_the_solve(self):
        out, solved, gds = self.run_flow(1)
        self.assertEqual(([e['code'] for e in out['errors']], solved, out['trusted']), (['gds_check_failed'], False, False))
        self.assertEqual(out['gds_check']['result']['args'][:2], [str(gds), 'PAS'])

    def test_a_passed_check_goes_on_and_is_in_the_receipt(self):
        out, solved, _gds = self.run_flow(0)
        self.assertTrue(solved)
        self.assertEqual((out['gds_check']['ok'], out['gds_check']['exit_code']), (True, 0))
        self.assertTrue(json.loads((Path(out['status_file']).parent / 'flow.json').read_text())['gds_check']['ok'])

    def test_profile(self):
        base = dict(interface='a', out_dir='b', native=NATIVE)
        self.assertEqual(flux_flow.normalize_profile(dict(base, gds_check=dict(command=['drc'])))[1], [])
        for bad in (dict(gds_check={}), dict(gds_check=dict(command='drc x')), dict(gds_check=dict(command=['drc'], timeout_seconds=0))):
            self.assertEqual([e['code'] for e in flux_flow.normalize_profile(dict(base, **bad))[1]], ['invalid_profile'])


if __name__ == '__main__':
    unittest.main()
