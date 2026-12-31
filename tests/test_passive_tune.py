"""W3: exact switch mode, area cap, TAP lead end (contract 27.9 items 2 / 3), passive_tune glue."""
import copy
import json
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import backend
import flux_api
import passive_registry as reg
import passive_tune as pt
from test_interface_v1 import interface, TECH, TANK


def _pins(design):
    out = flux_api.generate(design, TECH, include_geometry=False)
    return out, {p['name']: p for p in out['pins']}


def _tank_iface():
    iface = interface()
    for m in iface['passive']['magnets']:
        if m['name'] == 'IND_TANK':
            m['targets'] = {'L': 1.0, 'f0': 10e9}
    return iface


def _fmp_available():
    try:
        pt._fmp()
        return True
    except Exception:
        return False


class TapLeadEndTests(unittest.TestCase):
    def test_default_normalizes_away(self):
        n = backend.normalize_design(dict(TANK))
        self.assertNotIn('tap_lead_end', n['parameters'])
        n = backend.normalize_design(dict(TANK, parameters=dict(TANK['parameters'], tap_lead_end=0)))
        self.assertNotIn('tap_lead_end', n['parameters'])

    def test_differential_tap_pin_follows_tap_lead_end(self):
        out, pins = _pins(TANK)
        self.assertTrue(out['ok'], out['errors'])
        top = pins['CTAP']['bbox'][1][1]
        out2, pins2 = _pins(dict(TANK, parameters=dict(TANK['parameters'], tap_lead_end=top - 30)))
        self.assertTrue(out2['ok'], out2['errors'])
        self.assertAlmostEqual(pins2['CTAP']['bbox'][1][1], top - 30, places=3)
        self.assertEqual(pins2['L1']['bbox'], pins['L1']['bbox'])          # the legs keep their end
        short = flux_api.generate(dict(TANK, parameters=dict(TANK['parameters'], tap_lead_end=10)), TECH)
        self.assertIn('tap_lead_end_short', [e['code'] for e in short['errors']])

class ExactSwitchTests(unittest.TestCase):
    def _magnet(self, iface):
        return next(m for m in iface['passive']['magnets'] if m['name'] == 'IND_TANK')

    def test_exact_keeps_parameters(self):
        iface = _tank_iface()
        m = self._magnet(iface)
        out = reg.switch(m, 'differential_inductor', technology=TECH, mode='exact', memory=False,
                         overrides={'inner_diameter': 100, 'width': 8})
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['magnet']['params']['inner_diameter'], 100)
        self.assertEqual(out['magnet']['params']['width'], 8)
        # footprint mode would have refitted the diameter
        fp = reg.switch(m, 'differential_inductor', technology=TECH, mode='footprint', memory=False,
                        overrides={'inner_diameter': 100, 'width': 8})
        self.assertNotEqual(fp['magnet']['params']['inner_diameter'], 100)

    def test_area_cap(self):
        iface = _tank_iface()
        m = self._magnet(iface)
        out = reg.switch(m, 'differential_inductor', technology=TECH, mode='exact', memory=False,
                         overrides={'inner_diameter': 200}, max_extent=80)
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'area_exceeded')
        ok = reg.switch(m, 'differential_inductor', technology=TECH, mode='exact', memory=False,
                        overrides={'inner_diameter': 200}, max_extent=200)
        self.assertTrue(ok['ok'], ok['errors'])
        self.assertEqual(ok['size']['max_extent'], 200)

    def test_unknown_mode(self):
        out = reg.switch(self._magnet(_tank_iface()), 'differential_inductor', mode='bogus')
        self.assertEqual(out['errors'][0]['code'], 'unknown_mode')

    def test_pgs_follows_the_coil(self):
        iface = _tank_iface()
        m = self._magnet(iface)
        m['design'] = dict(m['design'], parameters=dict(m['design']['parameters'], pgs_enabled=True, pgs_extent=80.0))
        before = reg._measure(reg.magnet_design(m), TECH)[1]
        out = reg.switch(m, 'differential_inductor', technology=TECH, mode='exact', memory=False,
                         overrides={'inner_diameter': 80})
        self.assertTrue(out['ok'], out['errors'])
        self.assertIn('pgs_refit', out)
        self.assertAlmostEqual(out['pgs_refit']['new_extent'], round(80.0 * out['new_extent'] / before, 3), places=3)

    def test_exact_preserves_sampled_pgs_extent(self):
        magnet = self._magnet(_tank_iface())
        params = dict(magnet['design']['parameters'], pgs_enabled=True, pgs_extent=80.0)
        magnet['design'] = dict(magnet['design'], parameters=params)
        result = reg.switch(magnet, 'differential_inductor', technology=TECH, mode='exact', memory=False,
                            overrides={'inner_diameter': 80, 'pgs_extent': 55})
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['magnet']['design']['parameters']['pgs_extent'], 55)
        self.assertEqual(result['magnet']['pgs']['extent'], 55)

    def test_tap_lead_reaches_the_planned_landing(self):
        iface = _tank_iface()
        m = self._magnet(iface)
        _, pins = _pins(reg.magnet_design(m))
        planned = pins['CTAP']['bbox']
        # a slightly smaller coil: the lead still reaches the Active TAP point (within reach)
        out = reg.switch(m, 'differential_inductor', technology=TECH, mode='exact', iface=iface, memory=False,
                         overrides={'inner_diameter': 110})
        self.assertTrue(out['ok'], out['errors'])
        row = out['tap_leads'][0]
        self.assertEqual(row['connection_point'], 'TAP__CT')
        _, new_pins = _pins(out['magnet']['design'])
        box = new_pins['CTAP']['bbox']
        if row['status'] == 'reached':
            self.assertLessEqual(box[0][1], 160 + 1e-6)
            self.assertGreaterEqual(box[1][1], 160 - 1e-6)
            self.assertFalse([q for q in out['active_requests'] if q['connection_point'] == 'TAP__CT'])
        # a much smaller coil: unreachable -> the lead keeps its own end (not the legs' end) and Active is asked
        far = reg.switch(m, 'differential_inductor', technology=TECH, mode='exact', iface=iface, memory=False,
                         overrides={'inner_diameter': 90})
        self.assertTrue(far['ok'], far['errors'])
        self.assertEqual(far['tap_leads'][0]['status'], 'unreachable')
        self.assertLess(_pins(far['magnet']['design'])[1]['CTAP']['bbox'][1][1], planned[1][1])
        self.assertIn('TAP__CT', [q['connection_point'] for q in far['active_requests']])


class TuneGlueTests(unittest.TestCase):
    def test_targets_from_design_l(self):
        iface = interface()
        m = iface['passive']['magnets'][0]
        m['design_l_nh'] = {'inductor': 1.2}
        iface['passive']['em_spec'] = {'f0_hz': 9e9}
        cls, t = pt.targets_of(iface, m)
        self.assertEqual((cls, t['L'], t['f0']), ('inductor', 1.2, 9e9))

    def test_leg_terminals_and_area(self):
        iface = _tank_iface()
        m = iface['passive']['magnets'][0]
        legs = pt.leg_terminals(iface, m, TECH)
        self.assertEqual(sorted(legs), ['N', 'P'])
        far = {k: v['anchor_um'] for k, v in legs.items()}
        self.assertTrue(all(abs(v - 190.0) < 1e-6 for v in far.values()), far)      # the GM points, not B0
        cap, caps = pt.available_extent(iface, m)
        self.assertEqual(cap, min(c['extent_um'] for c in caps))
        self.assertIn('nearest leg connection point', [c['source'] for c in caps])
        self.assertAlmostEqual(next(c['extent_um'] for c in caps if c['source'] == 'nearest leg connection point'),
                               103 - 0.5 - pt.POINT_MARGIN_UM)

    def test_fmp_unavailable(self):
        saved = pt._fmp
        try:
            def boom():
                raise ImportError('no modelpack')
            pt._fmp = boom
            out = flux_api.passive_tune(_tank_iface(), 'IND_TANK', TECH)
        finally:
            pt._fmp = saved
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'fmp_unavailable')

    @unittest.skipUnless(_fmp_available(), 'quick models of the model fitter not importable (FMP_ROOT)')
    def test_tune_end_to_end(self):
        iface = _tank_iface()
        out = flux_api.passive_tune(iface, 'IND_TANK', TECH, search=dict(n_screen=60, n_seeds=2, max_steps=8),
                                    confirm_k=1)
        self.assertTrue(out['ok'], out.get('errors'))
        self.assertIn(out['status'], ('ok', 'target_unreachable'))
        self.assertTrue(out['confirmed'])
        sel = out['selected']
        self.assertIsNotNone(sel)
        spec = sel['switch_spec']['IND_TANK']
        self.assertEqual(spec['mode'], 'exact')
        self.assertIn(sel['structure'], reg.structures('inductor'))


if __name__ == '__main__':
    unittest.main()
