"""Leg pins positioned from the leg root (from_root_um) or at a point (at), and leg extension."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import flux_api
import leg_pins

TECH = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_a.json').read_text())
BASE = {'model': 'differential_inductor',
        'parameters': {'turns': 2, 'inner_diameter': 120, 'width': 10, 'spacing': 3, 'leg_length': 80,
                       'terminal_gap': 20, 'center_tap': True, 'pgs_enabled': False, 'ring_enabled': False}}


def design(layout=None, **parameters):
    out = copy.deepcopy(BASE)
    out['parameters'].update(parameters)
    if layout is not None:
        out['leg_pins'] = layout
    return out


class NormalizeTests(unittest.TestCase):
    def test_ratio_rows_are_unchanged(self):
        clean = leg_pins.normalize_layout({'L1': [{'name': 'a', 'ratio': 0.25, 'length': 2}]})
        self.assertEqual(clean, {'L1': [{'name': 'a', 'ratio': 0.25, 'length': 2.0}]})
        clean = leg_pins.normalize_layout({'L1': [{'name': 'a'}]})
        self.assertEqual(clean, {'L1': [{'name': 'a', 'ratio': 0.0, 'length': 1.0}]})

    def test_absolute_rows(self):
        clean = leg_pins.normalize_layout({'L1': [{'name': 'a', 'from_root_um': 12, 'length': 2},
                                                  {'name': 'b', 'at': [1, -2]}]})
        self.assertEqual(clean['L1'][0], {'name': 'a', 'from_root_um': 12.0, 'length': 2.0})
        self.assertEqual(clean['L1'][1], {'name': 'b', 'at': [1.0, -2.0], 'length': 1.0})

    def test_bad_absolute_rows(self):
        for pin in ({'name': 'a', 'ratio': 0.1, 'from_root_um': 3}, {'name': 'a', 'from_root_um': -1},
                    {'name': 'a', 'from_root_um': True}, {'name': 'a', 'at': [1]}, {'name': 'a', 'at': [1, float('nan')]},
                    {'name': 'a', 'at': 'x'}):
            with self.subTest(pin=pin):
                with self.assertRaises(ValueError):
                    leg_pins.normalize_layout({'L1': [pin]})


class PlacementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = flux_api.generate(design(), TECH)
        assert cls.base['ok'], cls.base['errors']
        cls.grid = cls.base['grid']
        cls.legs = {leg['id']: leg for leg in leg_pins.legs(cls.base['geometry'], cls.grid)}

    def test_from_root_centre(self):
        leg = self.legs['L1']
        port, problem = leg_pins.place(leg, {'name': 'x', 'from_root_um': 40.0, 'length': 2.0}, self.grid)
        self.assertIsNone(problem)
        self.assertAlmostEqual(port['leg_from_root'], 40.0)
        self.assertEqual(port['position_mode'], 'from_root_um')
        self.assertAlmostEqual(port['leg_distance'], leg['length'] - 40.0 - 1.0, places=6)
        # The same pin as a ratio gives the same rectangle.
        ratio = leg_pins.as_ratio(leg, {'name': 'x', 'from_root_um': 40.0, 'length': 2.0}, self.grid)
        again, _ = leg_pins.place(leg, ratio, self.grid)
        self.assertEqual(again['bbox'], port['bbox'])

    def test_at_projects_onto_the_centreline(self):
        leg = self.legs['L2']
        x = leg['centerline'][-1][0]
        port, problem = leg_pins.place(leg, {'name': 'x', 'at': [x + 3.0, -120.0], 'length': 2.0}, self.grid)
        self.assertIsNone(problem)
        centre = [(port['bbox'][0][k] + port['bbox'][1][k]) / 2 for k in (0, 1)]
        self.assertAlmostEqual(centre[0], x)
        self.assertAlmostEqual(centre[1], -120.0)
        self.assertEqual(port['position_mode'], 'at')

    def test_off_leg_and_before_root(self):
        leg = self.legs['L2']
        _port, problem = leg_pins.place(leg, {'name': 'x', 'at': [leg['centerline'][-1][0] + 20, -120.0], 'length': 1.0}, self.grid)
        self.assertEqual(problem['code'], 'leg_pin_off_leg')
        _port, problem = leg_pins.place(leg, {'name': 'x', 'from_root_um': 0.2, 'length': 1.0}, self.grid)
        self.assertEqual(problem['code'], 'leg_pin_before_root')

    def test_beyond_reports_extension(self):
        leg = self.legs['L1']
        _port, problem = leg_pins.place(leg, {'name': 'x', 'from_root_um': leg['length'] + 10, 'length': 2.0}, self.grid)
        self.assertEqual(problem['code'], 'leg_pin_beyond_leg')
        self.assertAlmostEqual(problem['required_extension_um'], 11.0)
        self.assertEqual(problem['leg'], 'L1')
        end = leg['centerline'][-1]
        _port, problem = leg_pins.place(leg, {'name': 'x', 'at': [end[0], end[1] - 5.0], 'length': 2.0}, self.grid)
        self.assertEqual(problem['code'], 'leg_pin_beyond_leg')
        self.assertAlmostEqual(problem['required_extension_um'], 6.0)


class GenerateTests(unittest.TestCase):
    def test_absolute_pins_do_not_move_with_the_leg_length(self):
        layout = {'L1': [{'name': 'TANK_P__GM', 'from_root_um': 60.0, 'length': 2.0}],
                  'L2': [{'name': 'TANK_N__GM', 'from_root_um': 60.0, 'length': 2.0}]}
        short = flux_api.generate(design(layout), TECH)
        long = flux_api.generate(design(layout, leg_length=140), TECH)
        self.assertTrue(short['ok'], short['errors'])
        self.assertTrue(long['ok'], long['errors'])
        pins = lambda out: {p['name']: p['bbox'] for p in out['pins']}
        self.assertEqual(pins(short)['TANK_P__GM'], pins(long)['TANK_P__GM'])
        self.assertEqual(pins(short)['TANK_N__GM'], pins(long)['TANK_N__GM'])

    def test_beyond_without_and_with_extension(self):
        layout = {'L1': [{'name': 'A', 'from_root_um': 120.0, 'length': 2.0}], 'L2': [{'name': 'B', 'ratio': 0.0}]}
        out = flux_api.generate(design(layout), TECH)
        self.assertFalse(out['ok'])
        error = next(e for e in out['errors'] if e['code'] == 'leg_pin_beyond_leg')
        self.assertGreater(error['required_extension_um'], 0)
        out = flux_api.generate(design(layout), TECH, extend_legs=True)
        self.assertTrue(out['ok'], out['errors'])
        ext = out['leg_extension']
        self.assertEqual(ext['parameter'], 'leg_length')
        self.assertAlmostEqual(ext['new'] - ext['old'], error['required_extension_um'])
        self.assertGreaterEqual(ext['legs']['L1']['new'], 121.0 - 1e-6)
        self.assertIn('leg_extended', [w['code'] for w in out['warnings']])
        self.assertEqual(out['design']['parameters']['leg_length'], ext['new'])
        # Only the legs grew: the coil and the leg roots stay.
        base = flux_api.generate(design(), TECH)
        longer = flux_api.generate(design(leg_length=ext['new']), TECH)
        roots = lambda o: {leg['id']: leg['centerline'][0] for leg in leg_pins.legs(o['geometry'], o['grid'])}
        self.assertEqual(roots(base)['L1'], roots(longer)['L1'])
        self.assertEqual(roots(base)['L2'], roots(longer)['L2'])
        body = lambda o: [p for p in o['geometry']['polygons'] if p['part'] == 'body']
        self.assertEqual(body(base), body(longer))

    def test_extension_limit(self):
        layout = {'L1': [{'name': 'A', 'from_root_um': 900.0, 'length': 2.0}]}
        out = flux_api.generate(design(layout), TECH, extend_legs=True)
        self.assertFalse(out['ok'])
        self.assertIn('leg_extension_limit', [e['code'] for e in out['errors']])

    def test_ratio_designs_are_untouched_by_extend_legs(self):
        layout = {'L1': [{'name': 'A', 'ratio': 0.5, 'length': 2.0}]}
        plain = flux_api.generate(design(layout), TECH)
        extended = flux_api.generate(design(layout), TECH, extend_legs=True)
        self.assertEqual(plain['geometry'], extended['geometry'])
        self.assertNotIn('leg_extension', extended)


if __name__ == '__main__':
    unittest.main()


class EmxContactTests(unittest.TestCase):
    def test_legacy_pins_keep_their_edge_ports(self):
        """Same-named ratio 0 / 0.025 pins (former edge snapping) are accepted again."""
        import emx_adapter
        layout = {'L1': [{'name': 'LEG_A', 'ratio': 0.0, 'length': 2.0}, {'name': 'LEG_A', 'ratio': 0.025, 'length': 1.0}],
                  'L2': [{'name': 'MID', 'ratio': 0.5, 'length': 1.0}]}
        out = flux_api.generate(design(layout), TECH)
        self.assertTrue(out['ok'], out['errors'])
        contract = emx_adapter.port_contract(out['geometry'])
        terminals = {row['name']: row for row in contract['terminals']}
        self.assertEqual(len(terminals['LEG_A']['regions']), 2)
        self.assertNotIn('contact', terminals['LEG_A'])
        self.assertNotIn('contact', terminals['MID'])
        self.assertEqual(terminals['MID']['regions'][0]['access_direction'], 'bottom')

    def test_bottom_contact_is_a_four_direction_pin(self):
        import emx_adapter
        layout = {'L1': [{'name': 'MID', 'from_root_um': 40.0, 'length': 2.0, 'contact': 'bottom'},
                         {'name': 'END', 'ratio': 0.0, 'length': 2.0, 'contact': 'edge'}]}
        out = flux_api.generate(design(layout), TECH)
        self.assertTrue(out['ok'], out['errors'])
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['MID']['access_direction'], 'internal')
        self.assertEqual(pins['END']['access_direction'], 'bottom')
        terminals = {row['name']: row for row in emx_adapter.port_contract(out['geometry'])['terminals']}
        self.assertEqual(terminals['MID']['contact'], 'bottom')
        self.assertNotIn('contact', terminals['END'])
        self.assertEqual(leg_pins.normalize_layout(layout)['L1'][0]['contact'], 'bottom')

    def test_edge_contact_needs_the_leg_end(self):
        layout = {'L1': [{'name': 'MID', 'from_root_um': 40.0, 'length': 2.0, 'contact': 'edge'}]}
        out = flux_api.generate(design(layout), TECH)
        self.assertIn('leg_pin_edge_contact', [e['code'] for e in out['errors']])
        with self.assertRaises(ValueError):
            leg_pins.normalize_layout({'L1': [{'name': 'a', 'contact': 'side'}]})

    def test_mixed_contacts_are_refused(self):
        import emx_adapter
        layout = {'L1': [{'name': 'X', 'ratio': 0.0, 'length': 2.0}, {'name': 'X', 'from_root_um': 40.0, 'length': 2.0, 'contact': 'bottom'}]}
        out = flux_api.generate(design(layout), TECH)
        self.assertTrue(out['ok'], out['errors'])
        with self.assertRaises(ValueError):
            emx_adapter.port_contract(out['geometry'])


class EditorPinTests(unittest.TestCase):
    def test_unedited_absolute_pins_are_saved_unchanged(self):
        """Saving the leg-pin editor must not turn untouched absolute pins into ratios."""
        import app
        base = flux_api.generate(design(), TECH)
        leg = {l['id']: l for l in leg_pins.legs(base['geometry'], base['grid'])}['L1']
        source = {'name': 'A', 'from_root_um': 40.0, 'length': 2.0, 'contact': 'bottom'}
        shown = app.editor_pin(leg, source, base['grid'])
        self.assertIn('ratio', shown)
        self.assertEqual(app.stored_pin(shown), source)
        moved = dict(shown, ratio=shown['ratio'] + 0.1)
        saved = app.stored_pin(moved)
        self.assertEqual(set(saved), {'name', 'ratio', 'length', 'contact'})
        renamed = dict(shown, name='B')
        self.assertEqual(app.stored_pin(renamed)['name'], 'B')
        self.assertNotIn('from_root_um', app.stored_pin(renamed))


if __name__ == '__main__':
    unittest.main()
