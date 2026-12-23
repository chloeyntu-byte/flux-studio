"""External design tool requests on the external UI API (GND port, PGS / ring overrides, preferred layout, TAP capability,
compat, extent, layouts for an Active signature, zh titles, store_as).  Public core edition: the differential inductor only."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
import flux_form
import passive_registry as reg
from test_core_ds_ui_api import _port_cases


def _pack_models():
    """Structure-pack models registered in this run (packs/ or FLUX_PACKS); the core alone has none."""
    import backend
    return {item['id'] for item in backend.models()} - {'differential_inductor'}


def _unloaded(models=('octagonal_inductor', 'coplanar_transformer', 'stacked_transformer')):
    return [model for model in models if model not in _pack_models()]


CORE_ONLY = 'structure packs are loaded: this check covers the core alone'

MODEL = 'differential_inductor'
GENERIC_A = ROOT / 'tests' / 'fixtures' / 'generic_a.json'
GROUND_PINS = {'GND_PGS': ['center', 0], 'GND_RING': ['top', 0]}


def tank_magnet(**params):
    """A placed differential inductor (center tap, PGS on) as the registry stores it."""
    design = {'model': MODEL,
              'parameters': dict({'turns': 2, 'width': 10.0, 'spacing': 3.0, 'inner_diameter': 150.0,
                                  'leg_length': 20.0, 'terminal_gap': 40.0, 'center_tap': True,
                                  'pgs_enabled': True, 'pgs_extent': 180.0, 'ring_enabled': False}, **params),
              'layers': {'body': 'M9', 'crossing': 'M8', 'tap': 'M7', 'pgs': 'M1', 'ground_route': 'M2',
                         'ring': 'AP'}}
    return {'name': 'L_TANK', 'role': 'inductor', 'origin': [0, 0], 'orientation': 'R0',
            'port_map': {'L1': 'P', 'L2': 'N', 'CTAP': 'CT'}, 'design': design}


def _shielded(model, params):
    """The case with PGS and ring on, the ring just outside the drawn body (nominal stack)."""
    bare = flux_api.generate({'model': model, 'parameters': dict(params, pgs_enabled=False, ring_enabled=False)},
                             flux_api._nominal_technology(), include_geometry=False)
    body = bare['metrics']['body_extent']
    return dict(params, pgs_enabled=True, ring_enabled=True, pgs_extent=round(body, 1),
                ring_extent=round(body + 15, 1))


def _two_metal_stack(path):
    tech = json.loads(Path(path).read_text())
    tech['layers'] = [l for l in tech['layers'] if l['name'] in ('M1', 'M2')]
    tech['vias'] = [v for v in tech['vias'] if {v.get('lower'), v.get('upper')} <= {'M1', 'M2'}]
    return tech


class GroundPortTests(unittest.TestCase):
    def test_registry_ground_port(self):
        registry = flux_api.passive_registry()
        for cls in ('inductor', 'transformer'):
            self.assertEqual(registry['classes'][cls]['ground'], ['GND'])
            self.assertNotIn('GND', registry['classes'][cls]['ports'])         # signal ports unchanged
        for entry in registry['structures']:
            gnd = entry['ground_ports']['GND']
            self.assertEqual(gnd['pins'], ['GND_PGS', 'GND_RING'])
            self.assertTrue(gnd['optional'])
            self.assertEqual(gnd['switch_any'], ['pgs_enabled', 'ring_enabled'])
            for layout in entry['port_layouts']:
                self.assertEqual(layout['ground'], GROUND_PINS)
            self.assertNotIn('GND', reg.port_table(entry['id']))
        for entry in flux_api.catalog()['structures']:
            for layout in entry['semantics']['port_layouts']:
                self.assertEqual(layout['ground'], GROUND_PINS)
        rule = reg.GROUND['GND']['enabled_when']
        for pgs in (True, False):
            for ring in (True, False):
                values = {'pgs_enabled': pgs, 'ring_enabled': ring}
                self.assertEqual(flux_api.eval_rule(rule, values), pgs or ring)
                self.assertEqual(reg.ground_present(values), pgs or ring)

    def test_ground_pins_match_geometry_in_every_layout(self):
        seen = set()
        for model, params in _port_cases():
            if (model, json.dumps(params, sort_keys=True)) in seen:
                continue
            seen.add((model, json.dumps(params, sort_keys=True)))
            with self.subTest(model=model, params=params):
                p = _shielded(model, params)
                for pgs, ring in ((True, True), (True, False), (False, True), (False, False)):
                    out = flux_api.sketch({'model': model, 'parameters': dict(p, pgs_enabled=pgs, ring_enabled=ring)})
                    self.assertTrue(out['ok'], (pgs, ring, out['errors']))
                    gnd = {q['name']: q for q in out['pins'] if q['name'].startswith('GND')}
                    self.assertEqual(set(gnd), {n for n, on in (('GND_PGS', pgs), ('GND_RING', ring)) if on})
                    if pgs:
                        self.assertEqual(gnd['GND_PGS']['position'], [0.0, 0.0])
                        self.assertEqual(gnd['GND_PGS']['layer'], out['layers']['pgs'])
                    if ring:
                        x, y = gnd['GND_RING']['position']
                        self.assertEqual(x, 0.0)
                        self.assertGreater(y, 0)
                        self.assertEqual(gnd['GND_RING']['access_direction'], 'top')
                        self.assertEqual(gnd['GND_RING']['layer'], out['layers']['ring'])

    def test_switch_keeps_ground_presence(self):
        for pgs, ring in ((True, True), (True, False), (False, True), (False, False)):
            magnet = tank_magnet(pgs_enabled=pgs, ring_enabled=ring, ring_extent=220.0)
            out = reg.switch(magnet, MODEL)
            self.assertTrue(out['ok'], out['errors'])
            self.assertEqual({k: out['ground'][k] for k in ('before', 'after')}, dict(before=pgs or ring, after=pgs or ring))
            self.assertEqual(out['ground']['pins'], sorted(n for n, on in (('GND_PGS', pgs), ('GND_RING', ring)) if on))
            p = out['magnet']['design']['parameters']
            self.assertEqual(reg.ground_present(p), pgs or ring)
            self.assertNotIn('ground_port_changed', [w['code'] for w in out['warnings']])

    def test_switch_refuses_removing_a_used_ground(self):
        magnet = tank_magnet(pgs_enabled=True, ring_enabled=True, ring_extent=220.0)
        off = {'pgs_enabled': False, 'ring_enabled': False}
        out = reg.switch(magnet, MODEL, overrides=off)
        self.assertTrue(out['ok'], out['errors'])                 # GND unused: allowed, reported
        self.assertIn('ground_port_changed', [w['code'] for w in out['warnings']])
        used = dict(magnet, port_map=dict(magnet['port_map'], GND_RING='GND'))
        out = reg.switch(used, MODEL, overrides=off)
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'ground_port_removed')


class SwitchGroundReferenceTests(unittest.TestCase):
    """Explicit layout requests and per-pin ground references on a structure switch."""

    def test_referenced_ground_pins_must_stay(self):
        magnet = tank_magnet(pgs_enabled=True, ring_enabled=True, ring_extent=220.0)
        ring_ref = dict(magnet, port_map=dict(magnet['port_map'], GND_RING='VSS'))
        out = reg.switch(ring_ref, MODEL, overrides={'ring_enabled': False})
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'ground_port_removed')
        self.assertEqual(out['errors'][0]['pins'], ['GND_RING'])
        self.assertEqual(out['errors'][0]['fields'], ['ring_enabled'])
        # the other pin may go
        ok = reg.switch(ring_ref, MODEL, overrides={'pgs_enabled': False})
        self.assertTrue(ok['ok'], ok['errors'])
        self.assertEqual(ok['ground']['pins'], ['GND_RING'])
        # a connection point on GND_PGS
        point_iface = {'active': {'connection_points': [{'name': 'G', 'magnet': magnet['name'], 'leg': 'GND_PGS'}]}}
        self.assertEqual(reg.ground_refs(magnet, point_iface), {'GND_PGS'})
        bad = reg.switch(magnet, MODEL, iface=point_iface, overrides={'pgs_enabled': False})
        self.assertEqual((bad['errors'][0]['code'], bad['errors'][0]['pins']), ('ground_port_removed', ['GND_PGS']))
        # generic GND: fine while either pin stays, removed when both go
        generic = dict(magnet, port_map=dict(magnet['port_map'], GND='VSS'))
        self.assertTrue(reg.switch(generic, MODEL, overrides={'ring_enabled': False})['ok'])
        both = reg.switch(generic, MODEL, overrides={'ring_enabled': False, 'pgs_enabled': False})
        self.assertEqual(both['errors'][0]['code'], 'ground_port_removed')
        self.assertEqual(both['errors'][0]['pins'], ['GND'])

    def test_switch_to_an_unregistered_structure_is_refused(self):
        # structures of a structure pack are not registered in the core
        for structure in _unloaded():
            out = flux_api.switch_structure(tank_magnet(), structure)
            self.assertFalse(out['ok'])
            self.assertEqual(out['errors'][0]['code'], 'unknown_structure')

    def test_same_structure_reuses_the_stored_design(self):
        out = flux_api.switch_structure(tank_magnet(), MODEL)
        self.assertTrue(out['ok'], out['errors'])
        self.assertIn('same_structure', [w['code'] for w in out['warnings']])
        self.assertEqual(out['attempts'][0]['source'], 'memory')
        self.assertEqual(out['magnet']['design']['parameters']['turns'], 2)


class SwitchOverrideTests(unittest.TestCase):
    def test_pgs_ring_overrides_reach_the_design(self):
        magnet = tank_magnet(pgs_enabled=True, ring_enabled=True, ring_extent=220.0)
        ov = {'ring_extent': 240.0, 'ring_width': 6.0, 'pgs_width': 0.6, 'pgs_shape': 'square'}
        for mode in ('footprint', 'exact'):
            out = flux_api.switch_structure(magnet, MODEL, mode=mode, overrides=ov)
            self.assertTrue(out['ok'], out['errors'])
            p = out['magnet']['design']['parameters']
            for k, v in ov.items():
                self.assertEqual(p[k], v, (mode, k))
            self.assertEqual(out['magnet']['ring']['extent'], 240.0)
            self.assertEqual(out['magnet']['pgs']['width'], 0.6)
        # without overrides the old values are kept
        out = flux_api.switch_structure(magnet, MODEL)
        self.assertEqual(out['magnet']['design']['parameters']['ring_extent'], 220.0)

    def test_layout_parameter(self):
        magnet = tank_magnet()
        ok = flux_api.switch_structure(magnet, MODEL, layout='same_side')
        self.assertTrue(ok['ok'], ok['errors'])
        self.assertEqual(ok['layout'], 'same_side')
        self.assertEqual(ok['layout_requested'], 'same_side')
        self.assertEqual(flux_api.switch_structure(magnet, MODEL, layout='nope')['errors'][0]['code'],
                         'unknown_layout')


class TapCapabilityTests(unittest.TestCase):
    def test_capability_comes_from_geometry(self):
        for technology, nominal in ((None, True), (str(GENERIC_A), False),
                                    (str(ROOT / 'tests' / 'fixtures' / 'generic_b.json'), False),
                                    (str(ROOT / 'tests' / 'fixtures' / 'generic_c.json'), False),
                                    (str(ROOT / 'tests' / 'fixtures' / 'generic_d.json'), False)):
            caps = flux_api.tap_capability(technology, offsets=False)
            self.assertIs(caps['nominal'], nominal)
            self.assertEqual(set(caps['structures']), set(reg.STRUCTURE_DATA))
            for structure, cases in caps['structures'].items():
                self.assertEqual(set(cases), {'CT'} if reg.structure_class(structure) == 'inductor'
                                 else {'PCT', 'SCT', 'PCT+SCT'})
                for case, item in cases.items():
                    if not item['capable']:
                        self.assertTrue(item['codes'])
                        continue
                    # the recorded probe really draws (re-generate it)
                    probe = item['probe']
                    params = dict(flux_api._models()[structure]['defaults'], pgs_enabled=False, ring_enabled=False)
                    params.update(probe['parameters'])
                    tech = flux_api._nominal_technology() if technology is None else technology
                    built = flux_api.generate({'model': structure, 'parameters': params, 'layers': probe['layers']},
                                              tech, include_geometry=False)
                    self.assertTrue(built['ok'], (structure, case, built['errors']))

    def test_registry_tap_capable(self):
        out = flux_api.passive_registry(technology=str(GENERIC_A), offsets=False)
        for entry in out['structures']:
            (name, caps), = entry['tap_capable'].items()
            self.assertEqual(name, 'generic_a')
            self.assertIs(caps['nominal'], False)
        nominal = flux_api.passive_registry(tap_capable=True, offsets=False)
        for entry in nominal['structures']:
            self.assertIs(entry['tap_capable']['flux_nominal']['nominal'], True)
        self.assertNotIn('tap_capable', flux_api.passive_registry()['structures'][0])

    def test_a_technology_without_tap_metal_room_is_not_capable(self):
        caps = flux_api.tap_capability(_two_metal_stack(GENERIC_A), [MODEL])['structures'][MODEL]
        self.assertIsNone(caps['CT']['capable'])
        self.assertTrue(caps['CT']['codes'])


class TapProbeTests(unittest.TestCase):
    def test_rule_sized_probes_and_null_when_exhausted(self):
        tech = json.loads(GENERIC_A.read_text())
        for layer in tech['layers']:
            layer['min_width'] = 9.0
        caps = flux_api.tap_capability(tech, [MODEL])['structures'][MODEL]['CT']
        self.assertIs(caps['capable'], True)
        self.assertGreaterEqual(caps['probe']['parameters']['width'], 9.0)
        self.assertFalse(caps['at_defaults'])
        # the caller's own parameters
        own = {'model': MODEL, 'parameters': {'width': 12, 'inner_diameter': 150,
                                              'pgs_enabled': False, 'ring_enabled': False}}
        checked = flux_api.tap_capability(tech, design=own)['structures'][MODEL]['CT']
        self.assertEqual(checked['design_check'], {'ok': True, 'codes': []})
        too_thin = dict(own, parameters=dict(own['parameters'], width=8))
        checked = flux_api.tap_capability(tech, design=too_thin)['structures'][MODEL]['CT']
        self.assertFalse(checked['design_check']['ok'])
        self.assertIs(checked['capable'], True)            # the probes still found an example
        # no metal room at all: never "false", null with the reason
        caps = flux_api.tap_capability(_two_metal_stack(GENERIC_A), [MODEL])['structures'][MODEL]['CT']
        self.assertIsNone(caps['capable'])
        self.assertEqual(caps['reason'], 'no_feasible_probe_found')
        self.assertTrue(caps['codes'])
        bad = flux_api.tap_capability(None, design={'model': 'nope'})
        self.assertEqual(bad['errors'][0]['code'], 'invalid_design')

    def test_probe_layer_set_is_the_registry_index(self):
        nominal = flux_api._nominal_technology()
        four = dict(copy.deepcopy(nominal), name='four_metals', technology='four_metals', nominal=False)
        keep = {'NM1', 'NM2', 'NM3', 'NM4'}
        four['layers'] = [l for l in four['layers'] if l['name'] in keep]
        four['vias'] = [v for v in four['vias'] if {v.get('lower'), v.get('upper')} <= keep]
        for tech in (four, nominal, str(GENERIC_A)):
            stack = reg._stack(tech)
            caps = flux_api.tap_capability(tech, offsets=False)
            for structure, cases in caps['structures'].items():
                for case, item in cases.items():
                    probe = item['probe']
                    if not probe or probe['layer_set'] is None:
                        continue
                    expected = reg._layer_set(reg.STRUCTURE_DATA[structure]['layer_sets'][probe['layer_set']], stack, {})
                    self.assertIsNotNone(expected, (structure, case, probe))
                    self.assertEqual({k: probe['layers'][k] for k in expected}, expected, (structure, case))


class CompatTests(unittest.TestCase):
    def test_records(self):
        out = flux_api.compat()
        self.assertEqual(out['schema'], 'flux.compat.v1')
        self.assertEqual(set(out['structures']), set(reg.STRUCTURE_DATA))
        for structure, item in out['structures'].items():
            self.assertIn('in_reference', item)
            self.assertEqual(set(item['layouts']), {l['id'] for l in reg.STRUCTURE_DATA[structure]['port_layouts']})
        self.assertIn('ground_port', out['features'])
        registry = flux_api.passive_registry()
        self.assertEqual(registry['compat']['reference'], out['reference'])
        self.assertEqual({e['id'] for e in registry['structures']}, set(out['structures']))
        self.assertTrue(all('in_reference' in e['compat'] for e in registry['structures']))


def _extent_matrix():
    """Validation cases of extent(): every port layout, wide windings, long legs, long TAP leads,
    large PGS / ring and every tap_lead."""
    tap = {MODEL: {'center_tap': True}}
    off = dict(pgs_enabled=False, ring_enabled=False)
    cases = [(m, dict(p, **off)) for m, p in _port_cases()]
    for m in tap:
        wide = {'width': 30, 'spacing': 3}
        cases += [(m, dict(off, **wide)), (m, dict(off, leg_length=300)),
                  (m, dict(off, pgs_enabled=True, pgs_extent=300)),
                  (m, dict(off, ring_enabled=True, ring_extent=400, ring_width=20))]
        for lead in ('auto', 'routed', 'lateral', 'none'):
            cases.append((m, dict(off, tap_lead=lead, **tap[m])))
            if lead in ('auto', 'routed'):
                cases.append((m, dict(off, tap_lead=lead, tap_lead_end=300, **tap[m])))
            cases.append((m, dict(off, tap_lead=lead, leg_length=200, **tap[m])))
    for t in (1, 2, 3):
        for lead in ('auto', 'routed', 'lateral'):
            cases.append((MODEL, dict(off, turns=t, center_tap=True, tap_lead=lead, tap_lead_end=260)))
    cases.append((MODEL, dict(off, turns=1, center_tap=True, tap_lead='lateral', leg_length=250)))
    cases.append((MODEL, dict(pgs_enabled=True, pgs_extent=250, pgs_shape='circle', ring_enabled=False)))
    cases.append((MODEL, dict(pgs_enabled=True, pgs_extent=120, ring_enabled=True, ring_extent=180,
                              ring_shape='octagon')))
    return cases


class ExtentTests(unittest.TestCase):
    def test_estimate_against_drawn_bounds(self):
        """Every side of bounds within uncertainty_um of the drawn bounds (an auto TAP lead that may fall back:
        the drawn bounds inside bounds_max + uncertainty); coil within coil_uncertainty_um."""
        import flux_ds
        tech = flux_api._nominal_technology()
        drawn_cases = 0
        for model, p in _extent_matrix():
            drawn = flux_api.generate({'model': model, 'parameters': p}, tech, include_geometry=False)
            if not drawn['ok']:
                continue
            drawn_cases += 1
            with self.subTest(model=model, params=p):
                est = flux_api.extent({'model': model, 'parameters': p})
                self.assertTrue(est['ok'], est['errors'])
                self.assertEqual(est['uncertainty_um'], flux_ds.EXTENT_UNCERTAINTY_UM)
                (dx0, dy0), (dx1, dy1) = drawn['bounds']
                (ex0, ey0), (ex1, ey1) = est['bounds']
                (mx0, my0), (mx1, my1) = est['bounds_max']
                tol = est['uncertainty_um'] + 1e-6
                # the envelope never lies inside the drawing by more than the uncertainty
                self.assertLessEqual(max(mx0 - dx0, my0 - dy0, dx1 - mx1, dy1 - my1), tol)
                if est['tap_lead_resolution'] != 'uncertain':
                    err = max(abs(dx0 - ex0), abs(dy0 - ey0), abs(dx1 - ex1), abs(dy1 - ey1))
                    self.assertLessEqual(err, tol, (est['bounds'], drawn['bounds']))
                if not any(p.get(k) for k in ('center_tap', 'pgs_enabled', 'ring_enabled')):
                    self.assertLessEqual(abs(max(-dx0, dx1) - est['coil_half_width']),
                                         est['coil_uncertainty_um'] + 1e-6)
        self.assertGreater(drawn_cases, 20)

    def test_warnings_and_errors(self):
        out = flux_api.extent({'model': MODEL, 'parameters': {'ring_extent': 50, 'pgs_extent': 40}})
        self.assertEqual({w['code'] for w in out['warnings']}, {'ring_extent_below_coil', 'pgs_extent_below_coil'})
        self.assertFalse(flux_api.extent({'model': MODEL, 'layers': 123})['ok'])
        self.assertFalse(flux_api.extent({'model': 'nope'})['ok'])
        for model in _unloaded(('octagonal_inductor',)):
            self.assertFalse(flux_api.extent({'model': model})['ok'])
        self.assertEqual(flux_api.extent({'model': MODEL})['port_layout'], 'same_side')


class FeasibleLayoutTests(unittest.TestCase):
    def test_every_registry_layout_finds_itself(self):
        for structure, data in reg.STRUCTURE_DATA.items():
            cls = reg.structure_class(structure)
            for layout in data['port_layouts']:
                legs = [dict(port=port, side=side, order=order) for port, (side, order) in layout['ports'].items()]
                out = flux_api.feasible_layouts({'class': cls, 'legs': legs})
                self.assertTrue(out['ok'], out['errors'])
                hits = [(o['structure'], o['layout'], o['move']) for o in out['layouts']]
                self.assertIn((structure, layout['id'], 'R0'), hits)
                for o in out['layouts']:
                    source = reg.STRUCTURE_DATA[o['structure']]['port_layouts'] if o['set'] is not None else \
                        flux_form.port_layouts(o['structure'])
                    ports = next(l for l in source if l['id'] == o['layout'])['ports']
                    self.assertEqual(reg.signature(ports, o['move']), out['signature'])

    def test_top_legs_and_bad_input(self):
        legs = [dict(port='P', side='top', order=-1), dict(port='N', side='top', order=1)]
        out = flux_api.feasible_layouts({'class': 'inductor', 'legs': legs})
        self.assertTrue(out['ok'], out['errors'])
        # legs on the top side: the bottom layout turned over
        self.assertIn((MODEL, 'same_side', 'MX'), [(o['structure'], o['layout'], o['move']) for o in out['layouts']])
        if not _pack_models():
            self.assertEqual(len(out['layouts']), 1)
        self.assertFalse(flux_api.feasible_layouts({'class': 'inductor', 'legs': legs[:1]})['ok'])
        self.assertFalse(flux_api.feasible_layouts({'class': 'capacitor', 'legs': []})['ok'])
        self.assertFalse(flux_api.feasible_layouts('x')['ok'])
        # no structure of the transformer class is registered in the core
        legs4 = [dict(port='P1', side='top', order=-2), dict(port='S1', side='top', order=-1),
                 dict(port='S2', side='top', order=1), dict(port='P2', side='top', order=2)]
        if not _pack_models():
            self.assertEqual(flux_api.feasible_layouts({'class': 'transformer', 'legs': legs4})['layouts'], [])

    def test_order_is_only_relative(self):
        """+-1, +-101 and um give the same layouts (order ranks the legs on one side)."""
        base = [('P', 'bottom', -3), ('N', 'bottom', 3)]
        results = []
        for scale in (1, 101 / 3.0, 250.0, 0.001):
            legs = [dict(port=p, side=s, order=o * scale) for p, s, o in base]
            out = flux_api.feasible_layouts({'class': 'inductor', 'legs': legs})
            results.append(sorted((o['structure'], o['layout'], o['move']) for o in out['layouts']))
        self.assertTrue(results[0])
        self.assertTrue(all(r == results[0] for r in results), results)
        legs = [dict(port='P', side='bottom', order=-101), dict(port='N', side='bottom', order=101)]
        far = flux_api.feasible_layouts({'class': 'inductor', 'legs': legs})
        near = flux_api.feasible_layouts({'class': 'inductor', 'legs': [dict(port='P', side='bottom', order=-1),
                                                                        dict(port='N', side='bottom', order=1)]})
        self.assertEqual(far['layouts'], near['layouts'])
        self.assertEqual(reg.signature({'P': ['bottom', -230.0], 'N': ['bottom', 230.0]}),
                         reg.signature({'P': ['bottom', -1], 'N': ['bottom', 1]}))


class ZhAndStoreAsTests(unittest.TestCase):
    def test_titles_and_exceptions_in_chinese(self):
        for entry in flux_api.catalog()['structures']:
            self.assertRegex(entry['title_zh'], r'[一-鿿]')
            self.assertRegex(entry['description_zh'], r'[一-鿿]')
            sem = entry['semantics']
            self.assertEqual(len(sem['exceptions_zh']), len(sem['exceptions']))
            self.assertEqual(flux_api.form_rules(entry['id'])['title_zh'], entry['title_zh'])

    def test_store_as_matches_registry_shared(self):
        for structure in reg.STRUCTURE_DATA:
            fields = {f['name']: f for f in flux_api.form_rules(structure)['fields']}
            for group, mapping in reg.SHARED.items():
                for key, name in mapping.items():
                    self.assertEqual(fields[name]['store_as'], dict(group=group, key=key, path='%s.%s' % (group, key)))
            self.assertFalse([n for n, f in fields.items() if 'store_as' in f and
                              n not in {v for m in reg.SHARED.values() for v in m.values()}])


if __name__ == '__main__':
    unittest.main()
