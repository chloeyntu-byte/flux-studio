"""PGS / ground ring sizes that follow the coil: blank = outer edge of the outermost turn + 10 / + 30 um."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import backend
import emx_campaign
import emx_page
import emx_search
import flux_api
import geometry
import interface_v1
import passive_registry
import structures
from test_interface_v1 import TECH, fake_nport, interface

MODEL = 'differential_inductor'
SIZES = dict(turns=2, width=6, spacing=4, leg_length=45, terminal_gap=12)
FORMER = dict(pgs_extent=95, ring_extent=103)


def design(diameter=110, **parameters):
    return dict(model=MODEL, parameters=dict(SIZES, inner_diameter=diameter, **parameters))


def shapes(result):
    return [result['geometry'][key] for key in ('polygons', 'vias', 'ports')]


class DrawnSizeTests(unittest.TestCase):
    def draw(self, value, **options):
        result = flux_api.generate(value, TECH, **options)
        self.assertTrue(result['ok'], result['errors'])
        return result

    def test_sizes_follow_the_coil_and_equal_the_same_numbers(self):
        for diameter, width in ((60, 6), (110, 6), (110.33, 6.17), (260, 12)):
            for extra in ({}, dict(pgs_connect_ring=True, ring_width=8), dict(ring_shape='octagon', pgs_shape='square')):
                with self.subTest(diameter=diameter, width=width, extra=extra):
                    out = self.draw(design(diameter, **dict(extra, width=width)))
                    sizes, body, grid = out['shield_extents'], out['metrics']['body_extent'], out['grid']
                    for name, margin in (('pgs_extent', 10), ('ring_extent', 30)):
                        self.assertGreaterEqual(sizes[name], body + margin - 1e-9)
                        self.assertLess(sizes[name], body + margin + grid)
                        self.assertAlmostEqual(sizes[name] / grid, round(sizes[name] / grid), places=5)
                        self.assertIsNone(out['design']['parameters'][name])
                    self.assertEqual(out['metrics']['ring_inner_radius'], sizes['ring_extent'])
                    self.assertLessEqual(out['metrics']['actual_pgs_extent'], sizes['pgs_extent'] + 1.01 * grid)
                    self.assertEqual(shapes(out), shapes(self.draw(design(diameter, **dict(extra, width=width, **sizes)))))

    def test_center_taps_are_routed_around_the_ring_that_is_drawn(self):
        layers = {item['name'] for item in TECH['layers']}
        for lead in ('auto', 'routed', 'lateral'):
            for link in (False, True):
                for ring in (None, sorted(layers, key=lambda n: next(i['order'] for i in TECH['layers'] if i['name'] == n))[-3]):
                    value = design(140, center_tap=True, tap_lead=lead, pgs_connect_ring=link, ring_width=8)
                    if ring:
                        value['layers'] = dict(ring=ring)
                    with self.subTest(lead=lead, link=link, ring=ring):
                        out = flux_api.generate(value, TECH)
                        fixed = copy.deepcopy(value)
                        body = self.draw(design(140))['metrics']['body_extent']
                        fixed['parameters'].update(geometry.shield_extents({}, extent=body, grid=out['grid']))
                        same = flux_api.generate(fixed, TECH)
                        self.assertEqual(out['ok'], same['ok'], out['errors'])
                        if out['ok']:
                            self.assertEqual(shapes(out), shapes(same))
                            self.assertIsNone(out['design']['parameters']['ring_extent'])

    def test_a_wrong_first_guess_of_the_ring_is_drawn_again(self):
        calls = []

        def draw(p):
            builder = geometry.GeometryBuilder(p, {}, TECH)
            builder.geometry['polygons'].append(dict(net='L', part='body', layer='x', points=[[0, 0], [40, 0], [40, 5]]))
            calls.append(builder._ring_extent())
            builder.geometry['metrics']['body_extent'] = 52.0
            return builder.result
        out = geometry.settle_auto_ring(draw, dict(ring_extent=None, pgs_enabled=False, ring_width=5), dict(ring='x'), TECH)
        self.assertEqual(calls, [70.0, 82.0])
        self.assertIsNone(out['parameters']['ring_extent'])
        self.assertEqual(out['geometry']['metrics']['auto_extents']['ring_extent'], 82.0)
        self.assertNotIn('_ring_probes', out)

    def test_a_number_is_kept_and_a_switched_off_shield_has_no_size(self):
        out = self.draw(design(110, pgs_extent=70, ring_extent=140))
        self.assertEqual(out['shield_extents'], dict(pgs_extent=70, ring_extent=140))
        self.assertNotIn('auto_extents', out['metrics'])
        out = self.draw(design(110, ring_enabled=False))
        self.assertIsNone(out['shield_extents']['ring_extent'])
        self.assertEqual(list(out['metrics']['auto_extents']), ['pgs_extent'])
        small = flux_api.generate(design(110, ring_extent=60), TECH)
        self.assertIn('ring_enclosure', {e['code'] for e in small['errors']})
        for bad in ('abc', True, -1):
            self.assertFalse(flux_api.check(design(110, ring_extent=bad))['ok'], bad)

    def test_short_legs_end_inside_the_ring(self):
        # the ring takes no notice of the legs, automatic or not: only their metal decides whether they may cross it
        out = self.draw(design(110, leg_length=20, ring_enabled=True))
        ends = [-pin['bbox'][0][1] for pin in out['pins'] if pin['name'] in ('L1', 'L2')]
        self.assertTrue(all(end < out['shield_extents']['ring_extent'] for end in ends))


class StoredDesignTests(unittest.TestCase):
    def test_new_designs_are_automatic_and_old_files_keep_their_sizes(self):
        new = flux_api.normalize(design())['parameters']
        old = flux_api.normalize(design(), stored=True)['parameters']
        self.assertEqual([new[k] for k in FORMER], [None, None])
        self.assertEqual({k: old[k] for k in FORMER}, FORMER)
        for field in backend.models()[0]['parameter_schema']:
            if field['name'] in FORMER:
                self.assertIsNone(field['default'])
        blank = flux_api.normalize(design(pgs_extent=None, ring_extent=None), stored=True)['parameters']
        self.assertEqual([blank[k] for k in FORMER], [None, None])

    def test_a_preset_round_trip_keeps_automatic(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(backend, 'PRESETS', Path(folder)):
            backend.save_preset('Follows', design())
            self.assertIsNone(backend.load_preset('Follows')['design']['parameters']['ring_extent'])
            (Path(folder) / 'Before.json').write_text(json.dumps(dict(schema='tfgen.design.v2', design=design())))
            self.assertEqual(backend.load_preset('Before')['design']['parameters']['ring_extent'], 103)

    def test_digest(self):
        blank = design(pgs_extent=None, ring_extent=None)
        self.assertEqual(flux_api.design_digest(design()), flux_api.design_digest(blank))
        self.assertNotEqual(flux_api.design_digest(design(), stored=True), flux_api.design_digest(blank, stored=True))
        canonical = flux_api.canonical_design(blank, stored=True)
        self.assertNotIn('ring_extent', canonical['parameters'])
        self.assertEqual(flux_api.canonical_design({k: v for k, v in canonical.items() if k != 'schema'}), canonical)

    def test_a_hand_off_without_geometry_is_automatic(self):
        import ds_handoff
        schema = {f['name']: flux_api._field_entry(f, MODEL) for f in flux_api._models()[MODEL]['parameter_schema']}
        done, taken = ds_handoff.complete_sizes(dict(pgs_enabled=True), schema, dict(inner_diameter='90'), {})
        self.assertEqual([done[k] for k in FORMER], [None, None])
        self.assertEqual(taken, ['inner_diameter'])
        entry = flux_api._technology_entry(TECH)
        free = ds_handoff.baseline_design(entry, MODEL, None, MODEL, dict(pgs_enabled=True, center_tap=False), {})
        self.assertEqual([free['parameters'][k] for k in FORMER], [None, None])
        sized = ds_handoff.baseline_design(entry, MODEL, None, MODEL, dict(SIZES, inner_diameter=110), {})
        self.assertEqual({k: sized['parameters'][k] for k in FORMER}, FORMER)


class ReaderTests(unittest.TestCase):
    def test_extent_estimate(self):
        out = flux_api.extent(design())
        self.assertTrue(out['ok'], out)
        self.assertEqual((out['ring']['extent'], out['pgs']['extent']), (out['coil_half_width'] + 30, out['coil_half_width'] + 10))
        self.assertTrue(out['ring']['automatic'] and out['pgs']['automatic'])
        self.assertEqual(out['warnings'], [])
        self.assertNotIn('automatic', flux_api.extent(design(ring_extent=200))['ring'])

    def test_the_fitter_gets_numbers(self):
        import flux_quick
        for technology in (None, TECH):
            normalized = flux_api.normalize(design())
            params = flux_api.canonical_design(design())['parameters']
            out = flux_quick._model_parameters(params, MODEL, technology, normalized, {})
            self.assertAlmostEqual(out['ring_extent'] - out['pgs_extent'], 20, places=2)
            self.assertGreater(out['pgs_extent'], 55)
        off = flux_api.canonical_design(design(pgs_enabled=False, ring_enabled=False))['parameters']
        self.assertNotIn('ring_extent', flux_quick._model_parameters(off, MODEL, TECH, normalized, {}))

    def test_every_candidate_gets_its_own_size_unless_the_size_is_an_axis(self):
        normalized = dict(flux_api.normalize(design()), library='LIB', cell='base')
        entry = dict(flux_api._technology_entry(TECH), cds_lib='/w/cds.lib', workspace='/w', name='LIB', technology='any')
        entry['_tech'] = dict(entry['_tech'], library_path='/w/LIB')
        with mock.patch.dict(backend.LIBRARIES, {'LIB': entry}, clear=True), \
                mock.patch.object(backend, 'RUNTIME', dict(workspace='/w', cds_lib='/w/cds.lib')):
            source = backend.capture_generation_context(normalized)
        fields = {f['name']: f for f in source['fields']}
        drawn = flux_api.generate(design(), TECH)['shield_extents']
        self.assertEqual({k: fields[k]['automatic'] for k in FORMER}, drawn)
        self.assertEqual(emx_page._now_text(fields['ring_extent']), 'auto · ' + emx_page.ui_kit.pretty(drawn['ring_extent']))
        low, high = (float(v) for v in emx_page._suggested_range(fields['ring_extent']))
        self.assertTrue(drawn['ring_extent'] - 30 < low < drawn['ring_extent'] < high)

        def sizes(values):
            candidate = emx_campaign.complete_parameters(emx_search.apply_values(source['design'], values), source['fields'])
            preview = backend.preview_in_context(candidate, source)
            self.assertTrue(preview['ok'], preview['errors'])
            return candidate, geometry.shield_extents(candidate['parameters'], preview['geometry']['metrics'])
        first, a = sizes({'inner_diameter': 100.0})
        _second, b = sizes({'inner_diameter': 160.0})
        self.assertIsNone(first['parameters']['ring_extent'])
        self.assertEqual((b['ring_extent'] - a['ring_extent'], b['pgs_extent'] - a['pgs_extent']), (30, 30))
        self.assertEqual(sizes({'inner_diameter': 100.0, 'ring_extent': 150.0})[1], dict(a, ring_extent=150.0))
        row = dict(status='completed', snp_path='/x/a.s2p', id='c1', design=first, geometry=dict(metrics=dict(a)))
        record = emx_campaign._manifest([row])['records'][0]
        self.assertEqual({k: record[k] for k in FORMER}, a)

    def test_interface_magnets(self):
        def build(diameter, **shield):
            iface = interface()
            tank = next(m for m in iface['passive']['magnets'] if m['name'] == 'IND_TANK')
            parameters = tank['design']['parameters']
            parameters.pop('ring_extent', None)
            parameters.update(ring_enabled=True, inner_diameter=diameter, **shield)
            out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
            self.assertTrue(out['ok'], out['errors'])
            return iface, out
        iface, out = build(120, ring_extent=None)
        written = interface_v1.write_passive(iface, out, fake_nport(out))
        tank = next(m for m in written['passive']['magnets'] if m['name'] == 'IND_TANK')
        self.assertIsNone(tank['design']['parameters']['ring_extent'])
        self.assertAlmostEqual(tank['shield_extents']['ring_extent'], tank['coil_bounds'][1][0] - tank['origin'][0] + 30, places=2)
        self.assertEqual(interface_v1.em_dependency_hash(written), out['em_dep_hash'])
        self.assertEqual(interface_v1.em_status(written), 'current')
        # a larger coil moves the shield, and the EM dependency with it
        self.assertNotEqual(build(124, ring_extent=None)[1]['em_dep_hash'], out['em_dep_hash'])
        tail = next(m for m in written['passive']['magnets'] if m['name'] != 'IND_TANK')
        self.assertNotIn('shield_extents', tail)
        # a file from before: no key means the size it had
        old = next(r for r in build(120)[1]['instances'] if r['name'] == 'IND_TANK')
        self.assertEqual(old['design']['parameters']['ring_extent'], 103)

    def test_an_automatic_shield_under_the_legs_of_an_assembly_names_the_size_that_fits(self):
        # Passive_TOP leaves the metals under the legs to Active; the legs start at the coil edge
        def build(extent):
            iface = interface()
            tank = next(m for m in iface['passive']['magnets'] if m['name'] == 'IND_TANK')
            tank['design']['parameters'].update(pgs_enabled=True, pgs_extent=extent)
            return flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        errors = [e['message'] for e in build(None)['errors'] if e['code'] == 'assembly_leg_shadow']
        self.assertTrue(errors)
        fits = float(errors[0].rsplit('give pgs_extent, ', 1)[1].split(' um')[0])
        out = build(fits)
        self.assertTrue(out['ok'], out['errors'])

    def test_a_structure_switch_keeps_automatic(self):
        magnet = dict(name='L', structure=MODEL, params=dict(SIZES, inner_diameter=110),
                      pgs=dict(enabled=True, extent=None), ring=dict(enabled=False), layers={})
        out = passive_registry.switch(magnet, MODEL, technology=TECH, mode='exact', memory=False,
                                      overrides=dict(inner_diameter=130))
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['magnet']['pgs'], dict(enabled=True, extent=None))
        self.assertNotIn('pgs_refit', out)
        self.assertEqual(structures.migrate_design(dict(model=MODEL, parameters={})), dict(model=MODEL, parameters={}))


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires a private X display')
class FormTests(unittest.TestCase):
    def test_switch_hint_and_typed_number(self):
        import tkinter as tk
        import app
        root = tk.Tk()
        with mock.patch.object(app.messagebox, 'showwarning'):
            ui = app.TransformerApp(root, technology='example')

            def settle(done):
                end = time.time() + 30
                while time.time() < end:
                    root.update()
                    if done() and ui.preview_ok and not ui.dirty and not ui.preview_busy:
                        return
                    time.sleep(.01)
                self.fail(ui.status.get())
            settle(lambda: ui.geometry)
            line, value = ui.extent_lines['ring_extent'], ui.vars['ring_extent']
            shown = ui._drawn_extent('ring_extent')
            self.assertEqual((value.get(), line['value'].get()), ('', True))
            self.assertEqual(line['hint'].label.cget('text'), 'auto · ' + app.ui_kit.pretty(shown))
            line['box'].invoke()                                 # off: starts from the size drawn
            self.assertEqual((float(value.get()), line['value'].get()), (shown, False))
            settle(lambda: ui.applied_design['parameters']['ring_extent'] == shown)
            value.set(str(shown + 40))
            settle(lambda: ui.geometry['metrics']['ring_inner_radius'] == shown + 40)
            line['box'].invoke()                                 # on: blank again
            self.assertEqual(value.get(), '')
            settle(lambda: ui.geometry['metrics']['ring_inner_radius'] == shown)
            value.set('wide')                                    # typed text is refused, never taken as blank
            self.assertFalse(line['value'].get())
            self.assertTrue(ui.local_errors(ui.collect_design()))
            ui.destroy()


class SpacingScreenTests(unittest.TestCase):
    def test_a_gap_one_grid_step_below_the_rule_is_reported_between_different_nets(self):
        technology = dict(manufacturing_grid=0.005, layers=[dict(name='T', order=1, min_width=1, min_spacing=2)])

        def codes(gap, net='B'):
            shape = lambda x, name: dict(points=[[x, 0], [round(x + 5, 6), 0], [round(x + 5, 6), 5], [x, 5]], layer='T', net=name, part='body', width=5)
            polygons = [shape(0, 'A'), shape(round(5 + gap, 6), net)]
            errors = geometry.validate_geometry(dict(polygons=polygons, vias=[], ports=[], metrics={}), technology, ())[0]
            return [e['code'] for e in errors]
        self.assertEqual(codes(2.0), [])
        self.assertEqual(codes(1.995), ['metal_spacing'])
        self.assertEqual(codes(1.995, 'A'), [])                    # one net: snapping allowance


if __name__ == '__main__':
    unittest.main()
