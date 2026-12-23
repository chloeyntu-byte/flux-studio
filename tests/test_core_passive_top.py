"""Assembly (passive top level): transforms, pins, ring context, clearance checks, EMX port contract."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import emx_adapter
import flux_api
import leg_pins
import passive_top

TECH = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_a.json').read_text())
TANK = {'model': 'differential_inductor',
        'parameters': {'turns': 2, 'inner_diameter': 120, 'width': 10, 'spacing': 3, 'leg_length': 80,
                       'terminal_gap': 20, 'center_tap': True, 'tap_lead': 'routed',
                       'pgs_enabled': False, 'ring_enabled': False}}
TAIL = {'model': 'differential_inductor',
        'parameters': {'turns': 1, 'inner_diameter': 60, 'width': 6, 'spacing': 3, 'leg_length': 40,
                       'terminal_gap': 12, 'center_tap': False, 'pgs_enabled': False, 'ring_enabled': False}}


def assembly(**changes):
    out = {'schema': 'flux.assembly.v1', 'cell': 'TOY_PASSIVE',
           'instances': [
               {'name': 'IND_TANK', 'design': copy.deepcopy(TANK), 'origin': [0, 0], 'orientation': 'R0',
                'leg_pins': {'L1': [{'name': 'TANK_P__B0', 'from_root_um': 25, 'length': 2},
                                    {'name': 'TANK_P__GM', 'from_root_um': 75, 'length': 2}],
                             'L2': [{'name': 'TANK_N__B0', 'at_top': [15.0, -103.0], 'length': 2},
                                    {'name': 'TANK_N__GM', 'at_top': [15.0, -153.0], 'length': 2}],
                             'CTAP': [{'name': 'TAP__CT', 'ratio': 0.0, 'length': 2}]}},
               {'name': 'IND_TAIL', 'design': copy.deepcopy(TAIL), 'origin': [0, 260], 'orientation': 'MX',
                'leg_pins': {'L1': [{'name': 'SN__GM', 'ratio': 0.0, 'length': 2}],
                             'L2': [{'name': 'SN__VSS', 'ratio': 0.0, 'length': 2}]}}],
           'ring': {'outer': [[-170, -230], [170, 380]], 'width': 10, 'layer': 'M9'}}
    out.update(changes)
    return out


class TransformTests(unittest.TestCase):
    def test_orientations_are_orthogonal_and_invertible(self):
        for name in passive_top.ORIENTATIONS:
            t = passive_top.Transform([10, -5], name)
            for point in ([3, 7], [-2.5, 0.5]):
                self.assertEqual(t.inverse_point(t.point(point)), [float(point[0]), float(point[1])])
            # Directions stay axis directions and the four are permuted.
            self.assertEqual(sorted(t.direction(d) for d in passive_top.DIRECTIONS), sorted(passive_top.DIRECTIONS))

    def test_cadence_conventions(self):
        self.assertEqual(passive_top.Transform([0, 0], 'R90').point([1, 0]), [0, 1])
        self.assertEqual(passive_top.Transform([0, 0], 'MX').point([1, 2]), [1, -2])
        self.assertEqual(passive_top.Transform([0, 0], 'MY').point([1, 2]), [-1, 2])
        self.assertEqual(passive_top.Transform([0, 0], 'MXR90').point([1, 2]), [2, 1])
        self.assertEqual(passive_top.Transform([0, 0], 'MX').direction('bottom'), 'top')


class AssemblyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = flux_api.generate_assembly(assembly(), TECH)
        assert cls.out['ok'], cls.out['errors']

    def test_pins_and_port_order(self):
        names = [pin['name'] for pin in self.out['pins']]
        # passive top level pins only: the ring is EM context, not a passive top level terminal.
        self.assertEqual(names, ['TANK_P__B0', 'TANK_P__GM', 'TANK_N__B0', 'TANK_N__GM', 'TAP__CT', 'SN__GM', 'SN__VSS'])
        self.assertEqual(self.out['ports']['signals'], names)
        self.assertEqual(self.out['ports']['grounds'], [])
        self.assertEqual(self.out['em']['grounds'], ['GND_RING'])
        pins = {pin['name']: pin for pin in self.out['pins']}
        self.assertEqual(pins['TANK_N__B0']['center'], [15.0, -103.0])
        self.assertEqual(pins['TANK_N__GM']['center'], [15.0, -153.0])
        self.assertAlmostEqual(pins['TANK_P__GM']['from_root_um'], 75.0)
        self.assertEqual(pins['SN__GM']['instance'], 'IND_TAIL')
        self.assertEqual(pins['SN__GM']['access_direction'], 'top')       # MX turns the bottom legs up
        self.assertEqual(pins['TANK_P__B0']['layer'], 'M9')

    def test_instance_records(self):
        tank, tail = self.out['instances']
        single = flux_api.generate(dict(TANK, leg_pins=None), TECH)
        self.assertEqual(len(tank['geometry_hash']), 64)
        self.assertNotEqual(tank['geometry_hash'], tail['geometry_hash'])
        self.assertEqual([leg['leg'] for leg in tank['legs']], ['L1', 'L2', 'CTAP'])
        self.assertEqual(tail['legs'][0]['root'][1] < tail['legs'][0]['free_end'][1], True)
        self.assertEqual(tank['local_bounds'], single['bounds'])
        # Placement does not change the local hash; it changes the placed hash.
        moved = copy.deepcopy(assembly())
        moved['instances'][1]['origin'] = [0, 270]
        other = flux_api.generate_assembly(moved, TECH)
        self.assertTrue(other['ok'], other['errors'])
        self.assertEqual(other['instances'][1]['geometry_hash'], tail['geometry_hash'])
        self.assertNotEqual(other['instances'][1]['placed_hash'], tail['placed_hash'])

    def test_geometry_is_the_transformed_union(self):
        geometry = self.out['geometry']
        tank = flux_api.generate(dict(TANK, leg_pins=None), TECH)
        count = len(tank['geometry']['polygons'])
        self.assertEqual(sum(1 for p in geometry['polygons'] if p['instance'] == 'IND_TANK'), count)
        self.assertEqual(sum(1 for p in geometry['polygons'] if p['part'] == 'ring'), 0)
        self.assertEqual(sum(1 for p in self.out['em']['geometry']['polygons'] if p['part'] == 'ring'), 4)
        self.assertTrue(all(p['net'].startswith(('IND_TANK_', 'IND_TAIL_')) for p in geometry['polygons']))
        self.assertNotIn('GND_RING', [p['name'] for p in geometry['ports']])
        self.assertEqual(self.out['geometry_hash'], passive_top.digest(geometry))

    def test_ring_record(self):
        ring = self.out['ring']
        self.assertEqual(ring['inner'], [[-160.0, -220.0], [160.0, 370.0]])
        self.assertEqual(ring['layers'], ['M9'])
        self.assertEqual(len(ring['hash']), 64)

    def test_emx_contract(self):
        config = passive_top.emx_overrides(self.out)
        contract = emx_adapter.port_contract(self.out['em']['geometry'], config)
        ring_pin = next(p for p in self.out['em']['ports'] if p['name'] == 'GND_RING')
        self.assertEqual(ring_pin['bbox'], [[-5.0, 379.0], [5.0, 380.0]])
        self.assertEqual(contract['signals'], self.out['ports']['signals'])
        self.assertEqual(contract['grounds'], ['GND_RING'])
        self.assertEqual(contract['protocol'], 'fixed_ground_pins')
        self.assertEqual([d['pin'] for d in contract['definitions']], self.out['ports']['signals'] + ['GND_RING'])
        self.assertFalse(contract['definitions'][-1]['driven'])
        local = flux_api.generate_assembly(assembly(options={'reference': 'local'}), TECH)
        contract = emx_adapter.port_contract(local['em']['geometry'], passive_top.emx_overrides(local))
        self.assertEqual(contract['protocol'], 'local_returns')
        self.assertTrue(all(d['label'].endswith(':GND_RING') for d in contract['definitions']))


class AssemblyErrorTests(unittest.TestCase):
    def codes(self, data):
        out = flux_api.generate_assembly(data, TECH)
        self.assertFalse(out['ok'])
        return [e['code'] for e in out['errors']]

    def test_overlap_is_a_short(self):
        data = assembly()
        data['instances'][1]['origin'] = [0, 0]
        data['instances'][1]['orientation'] = 'R0'
        codes = self.codes(data)
        self.assertIn('assembly_short', codes)

    def test_spacing(self):
        data = assembly(ring=None)
        # Tail coil 1 grid step from... place it beside the tank, M9 to M9 just below the PDK spacing.
        data['instances'][1]['orientation'] = 'R0'
        data['instances'][1]['origin'] = [83 + 36 + 1.0, 0]
        codes = self.codes(data)
        self.assertIn('assembly_spacing', codes)

    def test_pin_name_conflict(self):
        data = assembly()
        data['instances'][1]['leg_pins']['L1'][0]['name'] = 'TANK_P__GM'
        self.assertIn('assembly_pin_conflict', self.codes(data))

    def test_default_names_collide(self):
        data = assembly()
        data['instances'][1]['leg_pins'] = None
        data['instances'][1]['design']['parameters']['center_tap'] = False
        data['instances'][0]['leg_pins'] = {'CTAP': [{'name': 'TAP__CT'}]}     # IND_TANK keeps L1/L2
        self.assertIn('assembly_pin_conflict', self.codes(data))

    def test_ring_enclosure_and_grid(self):
        self.assertIn('assembly_ring_enclosure', self.codes(assembly(ring={'outer': [[-100, -100], [100, 100]], 'width': 5, 'layer': 'M9'})))
        self.assertIn('assembly_ring', self.codes(assembly(ring={'outer': [[-170.001, -230], [170, 380]], 'width': 10, 'layer': 'M9'})))

    def test_bad_inputs(self):
        self.assertIn('assembly_invalid', self.codes({'instances': []}))
        data = assembly()
        data['instances'][1]['name'] = 'IND_TANK'
        self.assertIn('assembly_instance_name', self.codes(data))
        data = assembly()
        data['instances'][1]['orientation'] = 'R45'
        self.assertIn('assembly_orientation', self.codes(data))
        data = assembly()
        data['instances'][1]['origin'] = [0.0013, 260]
        self.assertIn('assembly_origin', self.codes(data))
        self.assertIn('assembly_option', self.codes(assembly(options={'pgs_ground': 'float'})))
        self.assertIn('assembly_option', self.codes(assembly(ring=None, options={'reference': 'local'})))

    def test_instance_errors_are_prefixed(self):
        data = assembly()
        data['instances'][0]['leg_pins']['L1'][1]['from_root_um'] = 200
        out = flux_api.generate_assembly(data, TECH)
        error = next(e for e in out['errors'] if e['code'] == 'leg_pin_beyond_leg')
        self.assertEqual(error['instance'], 'IND_TANK')
        data['instances'][0]['extend_legs'] = True
        data['ring'] = {'outer': [[-170, -330], [170, 380]], 'width': 10, 'layer': 'M9'}
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertTrue(out['instances'][0]['leg_extension']['extended'])

    def test_never_raises(self):
        out = flux_api.generate_assembly('nonsense', TECH)
        self.assertFalse(out['ok'])
        out = flux_api.generate_assembly(assembly(), None)
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'assembly_failed')


class PgsTests(unittest.TestCase):
    def pgs_assembly(self, **options):
        data = assembly(options=options)
        for instance in data['instances']:
            instance['design']['parameters'].update(pgs_enabled=True, pgs_extent=60)
        data['instances'][0]['design']['parameters']['pgs_extent'] = 75
        return data

    def test_pgs_ground_ring(self):
        out = flux_api.generate_assembly(self.pgs_assembly(), TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['ports']['grounds'], ['PGS_GND'])                 # one shared PGS_GND
        self.assertEqual(out['em']['grounds'], ['PGS_GND', 'GND_RING'])
        contract = emx_adapter.port_contract(out['em']['geometry'], passive_top.emx_overrides(out))
        self.assertNotIn('PGS_GND', contract['signals'])
        self.assertIn('PGS_GND', [d['pin'] for d in contract['definitions'] if not d['driven']])
        per = flux_api.generate_assembly(self.pgs_assembly(pgs_pins='per_instance'), TECH)
        self.assertEqual(per['em']['grounds'], ['IND_TANK__PGS_GND', 'IND_TAIL__PGS_GND', 'GND_RING'])

    def test_local_reference_ties_pgs_and_vdd_ring_to_the_gnd_ring(self):
        """with local returns the PGS must be in the port definitions, tied to the ring."""
        data = self.pgs_assembly(reference='local')
        data['ring'] = None
        data['rings'] = copy.deepcopy(TWO_RINGS)
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        em = out['em']
        self.assertEqual(em['grounds'], ['GND_RING'])
        labels = [(p['name'], p['layer']) for p in em['ports'] if p['kind'] == 'ground']
        self.assertIn(('GND_RING', 'M1'), labels)            # PGS centre pin carries the ring label
        self.assertIn(('GND_RING', 'M9'), labels)            # the VDD ring too
        self.assertIn(('GND_RING', 'AP'), labels)
        contract = emx_adapter.port_contract(em['geometry'], passive_top.emx_overrides(out))
        self.assertEqual(contract['protocol'], 'local_returns')
        terminal = next(t for t in contract['terminals'] if t['name'] == 'GND_RING')
        self.assertEqual(sorted(r['layer'] for r in terminal['regions']), ['AP', 'M1', 'M1', 'M9'])
        self.assertTrue(all(d['label'].endswith(':GND_RING') for d in contract['definitions']))
        self.assertIn('PGS', out['reference'])
        # The passive top level keeps its own PGS_GND pin for the top-level connection.
        self.assertEqual(out['ports']['grounds'], ['PGS_GND'])

    def test_pgs_ports_and_merged(self):
        out = flux_api.generate_assembly(self.pgs_assembly(pgs_ground='port', pgs_pins='merged'), TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertIn('PGS_GND', out['ports']['signals'])
        self.assertEqual(out['em']['grounds'], ['GND_RING'])
        contract = emx_adapter.port_contract(out['em']['geometry'], passive_top.emx_overrides(out))
        self.assertIn('PGS_GND', contract['signals'])
        figures = [p for p in out['pins'] if p['name'] == 'PGS_GND']
        self.assertEqual(len(figures), 2)
        self.assertEqual({p['net'] for p in figures}, {'PGS_GND'})


class ConstraintTests(unittest.TestCase):
    def test_contract_constraints_come_only_from_the_technology(self):
        self.assertEqual(passive_top.contract_constraints(TECH)['leg_layers'], ['M9'])
        bare = {k: v for k, v in TECH.items() if k != 'contract_constraints'}
        self.assertIsNone(passive_top.contract_constraints(bare))
        out = flux_api.generate_assembly(assembly(constraints='contract'), bare)
        self.assertTrue(out['ok'], out['errors'])
        self.assertIn('assembly_no_leg_layer_rules', [w['code'] for w in out['warnings']])

    def codes(self, data):
        out = flux_api.generate_assembly(data, TECH)
        return out, [e['code'] for e in out['errors']]

    def test_contract_constraints_pass_for_the_toy(self):
        out, codes = self.codes(assembly(constraints='contract'))
        self.assertTrue(out['ok'], out['errors'])
        self.assertIn('assembly_tap_lead_layer', [w['code'] for w in out['warnings']])   # the CT lead is on M7

    def test_double_underscore_names(self):
        out, _ = self.codes(assembly())
        self.assertIn('TANK_P__GM', [p['name'] for p in out['pins']])
        self.assertIsNotNone(passive_top.NAME.fullmatch('OUTP__B3'))

    def test_pgs_under_a_leg(self):
        data = assembly(constraints='contract')
        data['instances'][0]['design']['parameters'].update(pgs_enabled=True, pgs_extent=95)
        _out, codes = self.codes(data)
        self.assertIn('assembly_leg_shadow', codes)
        data['instances'][0]['design']['parameters']['pgs_extent'] = 75             # PGS under the coil only
        out, codes = self.codes(data)
        self.assertTrue(out['ok'], out['errors'])

    def test_leg_layer(self):
        data = assembly(constraints={'leg_layers': ['M8']})
        out, _codes = self.codes(data)
        self.assertIn('assembly_leg_layer', [w['code'] for w in out['warnings']])

    def test_keepout_and_declared_areas(self):
        keep = {'layer': 'M9', 'bbox': [[-20, -120], [-10, -110]], 'name': 'BRIDGE'}
        _out, codes = self.codes(assembly(constraints={'keepouts': [keep]}))
        self.assertIn('assembly_keepout', codes)
        keep = {'layer': 'M8', 'bbox': [[-40, -200], [40, -170]], 'name': 'LIM_BRIDGE'}
        out, codes = self.codes(assembly(constraints=dict(passive_top.contract_constraints(TECH), keepouts=[keep])))
        self.assertTrue(out['ok'], out['errors'])                                     # nothing of the passive part on M8 there
        area = {'layer': 'M8', 'bbox': [[-30, -190], [-5, -160]]}
        _out, codes = self.codes(assembly(constraints=dict(keepouts=[keep], passive_areas=[area])))
        self.assertIn('assembly_keepout', codes)

    def test_undeclared_m8_under_a_leg(self):
        data = assembly(constraints='contract')
        data['instances'][0]['design']['layers'] = {'body': 'M9', 'crossing': 'M8', 'tap': 'M7'}
        data['instances'][1]['origin'] = [0, -300]                                    # tail M8 cross-under lands under...
        data['ring'] = None
        tank = flux_api.generate_assembly(data, TECH)
        # Synthetic: an M8 strip of the tail placed in the tank's L1 footprint is reported.
        records = tank['instances'] if tank['ok'] else None
        if records:
            polygons = [dict(layer='M8', points=[[-17, -120], [-13, -120], [-13, -110], [-17, -110]], instance='IND_TAIL', part='crossing')]
            errors, warned = passive_top.check_constraints(records, polygons, [], dict(passive_top.contract_constraints(TECH)), 0.005)
            self.assertEqual([w['code'] for w in warned if w['code'] == 'assembly_undeclared_area'], ['assembly_undeclared_area'])
            area = {'layer': 'M8', 'bbox': [[-20, -125], [-10, -105]]}
            errors, _w = passive_top.check_constraints(records, polygons, [], dict(passive_top.contract_constraints(TECH), passive_areas=[area]), 0.005)
            self.assertEqual(errors, [])

    def test_min_leg_width(self):
        rule = [{'magnet': 'IND_TANK', 'leg': 'L1', 'min_width_um': 12}]
        _out, codes = self.codes(assembly(constraints={'min_leg_width': rule}))
        self.assertIn('assembly_min_leg_width', codes)
        rule = {'IND_TANK': {'L1': 8}}
        out, codes = self.codes(assembly(constraints={'min_leg_width': rule}))
        self.assertTrue(out['ok'], out['errors'])

    def test_connection_points_are_not_moved(self):
        out, _ = self.codes(assembly())
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['TANK_N__GM']['center'], [15.0, -153.0])
        data = assembly()
        data['instances'][0]['leg_pins']['L2'][1]['at_top'] = [15.0, -230.0]          # past the free end
        data['instances'][0]['extend_legs'] = True
        data['ring'] = {'outer': [[-170, -260], [170, 380]], 'width': 10, 'layer': 'M9'}
        out, _ = self.codes(data)
        self.assertTrue(out['ok'], out['errors'])
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['TANK_N__GM']['center'], [15.0, -230.0])
        self.assertEqual(pins['TANK_N__B0']['center'], [15.0, -103.0])
        leg = next(l for l in out['instances'][0]['legs'] if l['leg'] == 'L2')
        self.assertAlmostEqual(leg['free_end'][1], -231.0)                           # extended just past the farthest point


class RotationTests(unittest.TestCase):
    def test_r90_swaps_via_arrays(self):
        data = assembly(ring=None)
        data['instances'] = data['instances'][:1]
        data['instances'][0]['orientation'] = 'R90'
        data['instances'][0]['leg_pins']['L2'] = [{'name': 'TANK_N__GM', 'from_root_um': 75, 'length': 2}]
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        plain = flux_api.generate(dict(TANK, leg_pins=None), TECH)
        a = plain['geometry']['vias'][0]
        b = out['geometry']['vias'][0]
        self.assertEqual((b['rows'], b['columns']), (a['columns'], a['rows']))
        self.assertEqual(b['origin'], [-a['origin'][1], a['origin'][0]])
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['TANK_P__GM']['access_direction'], 'right')


class MetricsTests(unittest.TestCase):
    def test_pair_metrics_on_an_ideal_network(self):
        # The bundled ideal coupled 4-port: two pins per winding.
        fixture = ROOT / 'tests' / 'fixtures' / 'ideal_coupled.s4p'
        metadata = dict(ports=[dict(name=n) for n in ('A', 'B', 'C', 'D')], grounds=[], ground_protocol='fixed_ground_pins')
        rows = passive_top.pair_metrics(str(fixture), metadata, [('A', 'B'), ('C', 'D')], couplings=[(('A', 'B'), ('C', 'D'))])
        self.assertTrue(rows)
        some = next(value for f, value in rows.items() if f > 0)
        self.assertIn('L[A,B]', some)
        self.assertIn('k[A,B,C,D]', some)


if __name__ == '__main__':
    unittest.main()


TWO_RINGS = [{'role': 'gnd', 'outer': [[-133, -250], [133, 394]], 'width': 20, 'layer': 'AP'},
             {'role': 'vdd_ac_ground', 'outer': [[-133, -250], [133, 394]], 'width': 10, 'layer': 'M9'}]


class RingContextTests(unittest.TestCase):
    def test_gnd_and_vdd_rings(self):
        out = flux_api.generate_assembly(assembly(ring=None, rings=copy.deepcopy(TWO_RINGS)), TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['em']['grounds'], ['GND_RING', 'VDD_RING'])
        self.assertEqual([r['role'] for r in out['rings']], ['gnd', 'vdd_ac_ground'])
        self.assertEqual(out['ring']['layers'], ['AP'])
        layers = {p['layer'] for p in out['em']['geometry']['polygons'] if p['part'] == 'ring'}
        self.assertEqual(layers, {'AP', 'M9'})
        self.assertEqual(sum(1 for p in out['em']['geometry']['polygons'] if p['part'] == 'ring'), 8)
        contract = emx_adapter.port_contract(out['em']['geometry'], passive_top.emx_overrides(out))
        self.assertEqual(contract['grounds'], ['GND_RING', 'VDD_RING'])
        self.assertTrue(all(not d['driven'] for d in contract['definitions'] if d['pin'] in ('GND_RING', 'VDD_RING')))
        local = flux_api.generate_assembly(assembly(ring=None, rings=copy.deepcopy(TWO_RINGS), options={'reference': 'local'}), TECH)
        config = passive_top.emx_overrides(local)
        self.assertEqual(set(config['return_map'].values()), {'GND_RING'})
        self.assertEqual(config['ground_ports'], ['GND_RING'])        # the VDD ring carries the GND ring label

    def test_merged_ring_pins(self):
        out = flux_api.generate_assembly(assembly(ring=None, rings=copy.deepcopy(TWO_RINGS), options={'ring_pins': 'merged'}), TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['em']['grounds'], ['GND_RING'])
        self.assertEqual(len([p for p in out['em']['ports'] if p['name'] == 'GND_RING']), 2)

    def test_ring_hash_covers_both_rings(self):
        base = flux_api.generate_assembly(assembly(ring=None, rings=copy.deepcopy(TWO_RINGS)), TECH)
        rings = copy.deepcopy(TWO_RINGS)
        rings[1]['width'] = 12
        other = flux_api.generate_assembly(assembly(ring=None, rings=rings), TECH)
        self.assertTrue(other['ok'], other['errors'])
        self.assertNotEqual(base['ring_hash'], other['ring_hash'])
        self.assertEqual(base['rings'][0]['hash'], other['rings'][0]['hash'])
        gnd_only = flux_api.generate_assembly(assembly(ring=None, rings=copy.deepcopy(TWO_RINGS[:1])), TECH)
        self.assertNotEqual(gnd_only['ring_hash'], base['ring_hash'])

    def test_vdd_ring_crossing_a_leg(self):
        rings = copy.deepcopy(TWO_RINGS)
        for ring in rings:
            ring['outer'] = [[-133, -140], [133, 394]]       # the ring passes over the tank legs (they end at y = -163)
            ring['encloses'] = False
        out = flux_api.generate_assembly(assembly(ring=None, rings=rings), TECH)
        codes = [e['code'] for e in out['errors']]
        self.assertIn('assembly_ring_leg_cross', codes)
        crossing = [e for e in out['errors'] if e['code'] == 'assembly_ring_leg_cross']
        self.assertEqual({e['layer'] for e in crossing}, {'M9'})       # the ground ring over an M9 leg is no conflict
        out = flux_api.generate_assembly(assembly(ring=None, rings=rings[:1]), TECH)
        self.assertTrue(out['ok'], out['errors'])

    def test_bad_rings(self):
        rings = copy.deepcopy(TWO_RINGS)
        rings[1]['role'] = 'gnd'
        out = flux_api.generate_assembly(assembly(ring=None, rings=rings), TECH)
        self.assertIn('assembly_ring', [e['code'] for e in out['errors']])
        rings = copy.deepcopy(TWO_RINGS)
        rings[1]['role'] = 'vss'
        out = flux_api.generate_assembly(assembly(ring=None, rings=rings), TECH)
        self.assertIn('assembly_ring', [e['code'] for e in out['errors']])


class CanonicalHashTests(unittest.TestCase):
    def test_rules(self):
        # Canonical hashing: top-level revision/hash dropped, every float on 0.005 um.
        a = {'revision': 3, 'hash': 'x', 'points': [[1.0012, 2], [3.0, 4.9989]], 'name': 'A', 'n': 7}
        b = {'points': [[1.0, 2], [3.0, 5.0]], 'name': 'A', 'n': 7}
        self.assertEqual(passive_top.digest(a), passive_top.digest(b))
        self.assertEqual(passive_top.canonical_json(b), '{"n":7,"name":"A","points":[[1.0,2],[3.0,5.0]]}')
        import hashlib
        self.assertEqual(passive_top.digest(b), hashlib.sha256(passive_top.canonical_json(b).encode()).hexdigest())
        self.assertNotEqual(passive_top.digest({'x': {'revision': 1}}), passive_top.digest({'x': {}}))
        self.assertEqual(passive_top.digest({'k': 0.0012}), passive_top.digest({'k': 0.0}))
        self.assertEqual(passive_top.canonical_json({'k': -0.001}), '{"k":0.0}')

    def test_assembly_hashes_are_canonical(self):
        out = flux_api.generate_assembly(assembly(), TECH)
        self.assertEqual(out['geometry_hash'], passive_top.digest(out['geometry']))
        self.assertEqual(out['oa_geometry_sha256'], passive_top.raw_digest(out['geometry']))


class FootprintCheckTests(unittest.TestCase):
    """Footprint, keep-out and net-alias checks."""
    @classmethod
    def setUpClass(cls):
        cls.out = flux_api.generate_assembly(assembly(), TECH)
        assert cls.out['ok'], cls.out['errors']

    def shapes(self, layer, box):
        (x0, y0), (x1, y1) = box
        return [dict(layer=layer, points=[[x0, y0], [x1, y0], [x1, y1], [x0, y1]], instance='IND_TAIL', part='pgs')]

    def check(self, polygons, constraints):
        return [e['code'] for e in passive_top.check_constraints(self.out['instances'], polygons, [], constraints, 0.005)[0]]

    def test_shape_past_the_free_end_is_not_under_the_leg(self):
        rule = dict(passive_top.contract_constraints(TECH))
        # Tank leg L1 ends at y = -163 (x -20..-10).
        self.assertEqual(self.check(self.shapes('M6', [[-20, -165], [-10, -163]]), rule), [])
        self.assertEqual(self.check(self.shapes('M6', [[-20, -165], [-10, -162.995]]), rule), ['assembly_leg_shadow'])
        self.assertEqual(self.check(self.shapes('M6', [[-10, -120], [-5, -110]]), rule), [])        # beside the leg, touching

    def test_one_grid_keepout(self):
        keep = {'layer': 'M9', 'bbox': [[-15, -120], [-14.995, -110]], 'name': 'THIN'}
        codes = self.check([p for p in self.out['geometry']['polygons'] if p.get('instance')], dict(keepouts=[keep]))
        self.assertIn('assembly_keepout', codes)

    def test_ring_net_alias(self):
        ring = {'outer': [[-170, -230], [170, 380]], 'width': 10, 'layer': 'M9', 'net': 'IND_TANK_L'}
        out = flux_api.generate_assembly(assembly(ring=ring), TECH)
        self.assertIn('assembly_net_alias', [e['code'] for e in out['errors']])
        ring = dict(ring, net='GND_RING', pin='TANK_P__GM')
        out = flux_api.generate_assembly(assembly(ring=ring), TECH)
        self.assertIn('assembly_net_alias', [e['code'] for e in out['errors']])
        rings = copy.deepcopy(TWO_RINGS)
        rings[1]['net'] = 'GND_RING'
        out = flux_api.generate_assembly(assembly(ring=None, rings=rings), TECH)
        self.assertIn('assembly_net_alias', [e['code'] for e in out['errors']])
        out = flux_api.generate_assembly(assembly(ring=None, rings=rings, options={'shared_ground_nets': ['GND_RING']}), TECH)
        self.assertTrue(out['ok'], out['errors'])


class EmCellTests(unittest.TestCase):
    """The passive top level without rings; the EM cell instantiates it."""
    def test_prepare_emx_refuses_a_stale_passive_or_em_cell(self):
        out = flux_api.generate_assembly(assembly(), TECH)
        passive = dict(cell='P', library='L', geometry_hash='0' * 64)
        with self.assertRaisesRegex(ValueError, 'not this assembly'):
            passive_top.prepare_emx(passive, dict(passive_cell='P', em_hash='x'), out, None)
        passive['geometry_hash'] = out['oa_geometry_sha256']
        with self.assertRaisesRegex(ValueError, 'EM cell does not belong'):
            passive_top.prepare_emx(passive, dict(passive_cell='P', em_hash='x'), out, None)
        with self.assertRaisesRegex(ValueError, 'not this assembly'):
            passive_top.write_em_cell(out, 'L', None, dict(passive, geometry_hash='1' * 64))

    def test_em_view(self):
        out = flux_api.generate_assembly(assembly(ring=None, rings=copy.deepcopy(TWO_RINGS)), TECH)
        em = out['em']
        self.assertEqual(em['signals'], out['ports']['signals'])
        self.assertEqual(len(em['geometry']['polygons']), len(out['geometry']['polygons']) + 8)
        self.assertEqual(em['protocol'], 'fixed_ground_pins')
        self.assertEqual(em['bottom'], [])
        contract = flux_api.generate_assembly(assembly(options={'contract': True}), TECH)
        self.assertTrue(contract['ok'], contract['errors'])
        self.assertEqual(contract['em']['protocol'], 'local_returns')
        self.assertEqual(contract['em']['bottom'], ['TANK_N__B0', 'TANK_N__GM'])     # the at_top points
        self.assertEqual(passive_top.emx_overrides(contract)['options_text'], '--print-double --uniform-sources')
        self.assertEqual(passive_top.emx_overrides(out)['options_text'], '--print-double')       # no internal ports
        # Merged with the caller's options, not replaced.
        self.assertEqual(passive_top.emx_overrides(contract, {'options_text': '--x'})['options_text'],
                         '--x --print-double --uniform-sources')
        self.assertEqual(passive_top.emx_overrides(contract, {'options_text': '--uniform-sources --print-double'})['options_text'],
                         '--uniform-sources --print-double')


class LegOverrideTests(unittest.TestCase):
    """Leg width independent of the coil, polyline legs, declared pin rectangles."""
    def base(self):
        data = assembly(ring=None)
        data['instances'][0]['leg_pins'] = {
            'L1': [{'name': 'P_B0', 'at_top': [-16.0, -103.0], 'bbox_top': [[-22.0, -105.0], [-10.0, -101.0]], 'layer': 'M9'},
                   {'name': 'P_GM', 'at_top': [-16.0, -160.0], 'bbox_top': [[-22.0, -165.0], [-10.0, -155.0]], 'layer': 'M9'}],
            'L2': [{'name': 'N_GM', 'at_top': [16.0, -160.0], 'bbox_top': [[10.0, -165.0], [22.0, -155.0]], 'layer': 'M9'}]}
        data['instances'][0]['legs'] = {'L1': {'path': [[-16.0, -80.0], [-16.0, -165.0]], 'width': 12},
                                        'L2': {'path': [[16.0, -80.0], [16.0, -165.0]], 'width': 12}}
        return data

    def test_wider_straight_legs_and_declared_rectangles(self):
        out = flux_api.generate_assembly(self.base(), TECH)
        self.assertTrue(out['ok'], out['errors'])
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['P_GM']['bbox'], [[-22.0, -165.0], [-10.0, -155.0]])
        self.assertEqual(pins['P_B0']['bbox'], [[-22.0, -105.0], [-10.0, -101.0]])
        legs = {l['leg']: l for l in out['instances'][0]['legs']}
        self.assertEqual(legs['L1']['width'], 12.0)
        self.assertAlmostEqual(legs['L1']['length_um'], 85.0)
        self.assertEqual(legs['L1']['free_end'], [-16.0, -165.0])
        # The CT lead keeps its generated length.
        plain = flux_api.generate(dict(TANK, leg_pins=None), TECH)
        ct = next(l for l in leg_pins.legs(plain['geometry'], plain['grid']) if l['id'] == 'CTAP')
        self.assertAlmostEqual(legs['CTAP']['length_um'], ct['length'])
        geometry = out['geometry']
        stubs = [p for p in geometry['polygons'] if p.get('feature') == 'leg_stub']
        self.assertEqual({p['leg'] for p in stubs}, {'L1', 'L2'})
        # nothing of the replaced 85 um legs is left below the new legs' start (+ half width).
        self.assertGreaterEqual(min(pt[1] for p in stubs for pt in p['points']), -78.0 - 10.0 - 1e-6)  # >= one stub width
        old_leg = [p for p in geometry['polygons'] if p.get('instance') == 'IND_TANK' and p.get('part') == 'legs'
                   and p.get('feature') != 'assembly_leg']
        self.assertEqual(old_leg, [])
        widths = {p.get('leg'): p['width'] for p in geometry['polygons'] if p.get('feature') == 'assembly_leg'}
        self.assertEqual(widths, {'L1': 12.0, 'L2': 12.0})
        self.assertAlmostEqual(pins['P_GM']['from_root_um'], 80.0)

    def test_polyline_leg(self):
        data = self.base()
        data['instances'][0]['legs']['L1'] = {'path': [[-16.0, -80.0], [-16.0, -120.0], [-40.0, -120.0], [-40.0, -170.0]],
                                              'width': 10}
        data['instances'][0]['leg_pins']['L1'] = [
            {'name': 'P_X', 'at_top': [-28.0, -120.0], 'bbox_top': [[-30.0, -125.0], [-26.0, -115.0]], 'layer': 'M9'},
            {'name': 'P_END', 'at_top': [-40.0, -168.0], 'bbox_top': [[-45.0, -170.0], [-35.0, -166.0]], 'contact': 'edge'}]
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        pins = {p['name']: p for p in out['pins']}
        self.assertAlmostEqual(pins['P_X']['from_root_um'], 40.0 + 12.0)
        self.assertEqual(pins['P_END']['access_direction'], 'bottom')      # edge port at the free end
        self.assertEqual(pins['P_X']['access_direction'], 'left')          # no contact: faces the free end
        legs = {l['leg']: l for l in out['instances'][0]['legs']}
        self.assertAlmostEqual(legs['L1']['length_um'], 40 + 24 + 50)

    def test_bad_paths_and_pins(self):
        data = self.base()
        data['instances'][0]['legs']['L1']['path'] = [[-16.0, -80.0], [-26.0, -100.0]]          # not 0/45/90
        out = flux_api.generate_assembly(data, TECH)
        self.assertIn('assembly_leg_path', [e['code'] for e in out['errors']])
        data = self.base()
        data['instances'][0]['leg_pins']['L1'][0]['bbox_top'] = [[-25.0, -105.0], [-10.0, -101.0]]   # past the leg edge
        out = flux_api.generate_assembly(data, TECH)
        self.assertIn('assembly_pin_off_metal', [e['code'] for e in out['errors']])
        data = self.base()
        data['instances'][0]['legs']['CTAP'] = {'path': [[0, 0], [0, 10]]}
        out = flux_api.generate_assembly(data, TECH)
        self.assertIn('assembly_leg_override', [e['code'] for e in out['errors']])

    def test_active_m9_only_at_connection_points(self):
        """A leg may overlap an active-side M9 structure only at a declared connection point."""
        data = self.base()
        data['constraints'] = {'keepouts': [{'layer': 'M9', 'bbox': [[-22.0, -165.0], [-10.0, -155.0]], 'name': 'GM_BAR'}]}
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        data['constraints'] = {'keepouts': [{'layer': 'M9', 'bbox': [[-22.0, -165.0], [-10.0, -150.0]], 'name': 'GM_BAR'}]}
        out = flux_api.generate_assembly(data, TECH)
        self.assertIn('assembly_keepout', [e['code'] for e in out['errors']])


class LegTransitionTests(unittest.TestCase):
    """Pre-assembly with new coils: transition at the root, disconnected and over-coil legs, conflict report."""
    def data(self, path):
        data = assembly(ring=None)
        data['instances'] = data['instances'][:1]
        data['instances'][0]['leg_pins'] = {'L1': [{'name': 'P_GM', 'at_top': [-16.0, -160.0],
                                                    'bbox_top': [[-22.0, -165.0], [-10.0, -155.0]]}]}
        data['instances'][0]['design']['parameters']['leg_length'] = 5      # stub to y = -88
        data['instances'][0]['legs'] = {'L1': {'path': path, 'width': 12}}
        return data

    def test_root_bridge(self):
        data = self.data([[-16.0, -95.0], [-16.0, -165.0]])
        out = flux_api.generate_assembly(data, TECH)         # no bridging by default: disconnected
        self.assertIn('assembly_leg_disconnected', [e['code'] for e in out['errors']])
        data['instances'][0]['legs']['L1']['max_root_bridge_um'] = 20
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        leg = next(l for l in out['instances'][0]['legs'] if l['leg'] == 'L1')
        # Parallel leg: the allowed bridge is the junction rectangle (leg width) from the root into the leg.
        fill = leg['transition']['fill']
        self.assertEqual(fill[1][1], -78.0)                                   # from the root on the winding
        self.assertAlmostEqual(fill[1][0] - fill[0][0], 12.0)
        self.assertAlmostEqual(leg['transition']['lateral_offset_um'], -1.0)  # stub at x -15, leg at -16

    def test_disconnected_and_over_coil(self):
        out = flux_api.generate_assembly(self.data([[-80.0, -95.0], [-80.0, -165.0]]), TECH)
        self.assertIn('assembly_leg_disconnected', [e['code'] for e in out['errors']])
        # a root 37 um away from the same-net metal is not silently bridged.
        data = self.data([[-16.0, -125.0], [-16.0, -165.0]])
        data['instances'][0]['design']['parameters']['leg_length'] = 80
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])          # the 80 um stub reaches: kept only down to the new root
        data['instances'][0]['design']['parameters']['leg_length'] = 5
        out = flux_api.generate_assembly(data, TECH)
        self.assertIn('assembly_leg_disconnected', [e['code'] for e in out['errors']])
        out = flux_api.generate_assembly(self.data([[-16.0, -80.0], [-16.0, -120.0], [-70.0, -120.0], [-70.0, -30.0]]), TECH)
        self.assertIn('assembly_leg_over_coil', [e['code'] for e in out['errors']])

    def test_conflicts_are_reported_not_fatal(self):
        data = assembly(ring={'outer': [[-100, -100], [100, 100]], 'width': 5, 'layer': 'AP'}, options={'report_conflicts': True})
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertIn('assembly_ring_enclosure', [c['code'] for c in out['conflicts']])


class RingGapTests(unittest.TestCase):
    """Rings with openings (frame + gaps)."""
    def crossing(self, gaps=None):
        rings = copy.deepcopy(TWO_RINGS)
        for ring in rings:
            ring['outer'] = [[-133, -140], [133, 394]]
            ring['encloses'] = False
        if gaps is not None:
            rings[1]['gaps'] = gaps
        return assembly(ring=None, rings=rings)

    def test_gap_over_each_leg_removes_the_crossing(self):
        codes = [e['code'] for e in flux_api.generate_assembly(self.crossing(), TECH)['errors']]
        self.assertIn('assembly_ring_leg_cross', codes)
        # Leg width 10 at x -15 / 15, M9 spacing 2 each side: gaps 14 um wide.
        gaps = [[[-22, -140], [-8, -130]], [[8, -140], [22, -130]]]
        out = flux_api.generate_assembly(self.crossing(gaps), TECH)
        self.assertTrue(out['ok'], out['errors'])
        vdd = [p for p in out['ring_geometry']['polygons'] if p['ring_role'] == 'vdd_ac_ground']
        self.assertEqual(len(vdd), 6)                     # bottom side cut in three, plus three other sides
        self.assertEqual(out['rings'][1]['gaps'][0]['bbox'], [[-22.0, -140.0], [-8.0, -130.0]])
        # A gap that misses one leg leaves that crossing.
        out = flux_api.generate_assembly(self.crossing(gaps[:1]), TECH)
        self.assertEqual([e['code'] for e in out['errors']].count('assembly_ring_leg_cross') > 0, True)
        # The gaps are part of the ring hash.
        base = flux_api.generate_assembly(self.crossing([[[-22, -140], [-8, -130]], [[8, -140], [22, -130]]]), TECH)
        other = flux_api.generate_assembly(self.crossing([[[-23, -140], [-8, -130]], [[8, -140], [22, -130]]]), TECH)
        self.assertNotEqual(base['ring_hash'], other['ring_hash'])

    def test_pin_moves_off_a_gap_and_bad_gaps(self):
        rings = copy.deepcopy(TWO_RINGS[:1])
        rings[0]['gaps'] = [{'bbox': [[-20, 380], [20, 394]], 'layer': 'AP'}]
        out = flux_api.generate_assembly(assembly(ring=None, rings=rings), TECH)
        self.assertTrue(out['ok'], out['errors'])
        pin = out['em']['ports'][-1]['bbox']
        self.assertTrue(pin[1][0] <= -20 or pin[0][0] >= 20)
        rings[0]['gaps'] = [[[0.001, 0], [1, 1]]]
        out = flux_api.generate_assembly(assembly(ring=None, rings=rings), TECH)
        self.assertIn('assembly_ring', [e['code'] for e in out['errors']])


class RectangleTests(unittest.TestCase):
    """A declared rectangle belongs to its leg; mixed legs extend; every rectangle is a pin."""
    def base(self):
        data = assembly(ring=None)
        data['instances'] = data['instances'][:1]
        data['instances'][0]['leg_pins'] = {
            'L1': [{'name': 'P_B0', 'at_top': [-15.0, -103.0], 'bbox_top': [[-20.0, -105.0], [-10.0, -101.0]]}],
            'L2': [{'name': 'N_B0', 'at_top': [15.0, -103.0], 'bbox_top': [[10.0, -105.0], [20.0, -101.0]]}]}
        return data

    def test_rectangle_on_the_other_leg(self):
        data = self.base()
        data['instances'][0]['leg_pins']['L1'][0]['bbox_top'] = [[10.0, -105.0], [20.0, -101.0]]   # on L2 (same net)
        out = flux_api.generate_assembly(data, TECH)
        self.assertIn('assembly_pin_off_metal', [e['code'] for e in out['errors']])

    def test_mixed_leg_extends(self):
        data = self.base()
        data['instances'][0]['leg_pins']['L1'].append({'name': 'P_GM', 'at_top': [-15.0, -190.0], 'length': 2})
        out = flux_api.generate_assembly(data, TECH)
        self.assertIn('leg_pin_beyond_leg', [e['code'] for e in out['errors']])
        data['instances'][0]['extend_legs'] = True
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['P_GM']['center'], [-15.0, -190.0])
        self.assertEqual(pins['P_B0']['bbox'], [[-20.0, -105.0], [-10.0, -101.0]])
        legs = {l['leg']: l for l in out['instances'][0]['legs']}
        self.assertAlmostEqual(legs['L1']['free_end'][1], -191.0)
        self.assertAlmostEqual(legs['CTAP']['length_um'], 228.0)            # the CT lead is unchanged

    def test_every_rectangle_is_a_pin(self):
        data = self.base()
        data['instances'][0]['leg_pins']['L1'] = [
            {'name': 'P_GM', 'at_top': [-15.0, -110.0], 'bbox_top': [[-20.0, -112.0], [-10.0, -108.0]]},
            {'name': 'P_GM', 'at_top': [-15.0, -110.0], 'bbox_top': [[-20.0, -130.0], [-10.0, -126.0]]}]
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        figures = [p['bbox'] for p in out['pins'] if p['name'] == 'P_GM']
        self.assertEqual(sorted(figures), [[[-20.0, -130.0], [-10.0, -126.0]], [[-20.0, -112.0], [-10.0, -108.0]]])
        self.assertEqual(out['ports']['signals'].count('P_GM'), 1)          # one terminal, one EMX port


class JunctionNotchTests(unittest.TestCase):
    """A 12 um leg on an 11.5 um coil exit must not leave a same-layer spacing slot at the junction."""
    def test_wide_leg_junction(self):
        wide = {'model': 'differential_inductor',
               'parameters': {'turns': 2, 'inner_diameter': 133.0, 'width': 11.5, 'spacing': 3, 'leg_length': 5.0,
                              'terminal_gap': 24.0, 'center_tap': False, 'pgs_enabled': False, 'ring_enabled': False},
               'layers': {'body': 'M9', 'crossing': 'M8', 'tap': 'M7'}}
        data = {'cell': 'JUNCTION', 'instances': [{'name': 'L_TANK', 'design': wide, 'origin': [0, 0], 'orientation': 'R0',
                'legs': {'L1': {'path': [[-18.0, -94.0], [-18.0, -251.64]], 'width': 12.0},
                         'L2': {'path': [[18.0, -94.0], [18.0, -251.64]], 'width': 12.0}},
                'leg_pins': {'L1': [{'name': 'P', 'at_top': [-18.0, -249.14], 'bbox_top': [[-24.0, -251.64], [-12.0, -246.64]]}],
                             'L2': [{'name': 'N', 'at_top': [18.0, -249.14], 'bbox_top': [[12.0, -251.64], [24.0, -246.64]]}]}}]}
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        legs = {l['leg']: l for l in out['instances'][0]['legs']}
        # Root (winding centre line, y -86.75) to half a leg width into the leg; stub kept inside the coil only.
        self.assertEqual(legs['L2']['transition']['fill'], [[12.0, -100.0], [24.0, -86.75]])
        m9 = [p['points'] for p in out['geometry']['polygons'] if p['layer'] == 'M9']
        window = [[8.0, -100.0], [28.0, -76.0]]
        self.assertIsNone(passive_top.junction_notch(m9, window, 2.0, 0.005))
        without = [p['points'] for p in out['geometry']['polygons'] if p['layer'] == 'M9' and p.get('feature') != 'leg_transition']
        slot = passive_top.junction_notch(without, window, 2.0, 0.005)
        self.assertIsNotNone(slot)                                          # the former 1.5 um slot
        self.assertAlmostEqual(slot[0], 1.5, places=1)
        self.assertNotIn('same_net_spacing', [w['code'] for w in out['warnings']])


class ConditioningTests(unittest.TestCase):
    """conditioning flag, CT grounded by default, singular points skipped."""
    def test_ct_grounded_default_and_flags(self):
        fixture = ROOT / 'tests' / 'fixtures' / 'ideal_coupled.s4p'
        metadata = dict(ports=[dict(name='A'), dict(name='B'), dict(name='C', leg='CTAP'), dict(name='D')], grounds=[],
                        ground_protocol='fixed_ground_pins')
        rows = passive_top.pair_metrics(str(fixture), metadata, [('A', 'B')])
        some = next(v for f, v in rows.items() if f > 0)
        self.assertEqual(some['ground'], ['C'])
        for key in ('L[A,B]', 'L[A,B]|ct_open', 'cond_open_z', 'untrusted', 'untrusted|ct_open'):
            self.assertIn(key, some)
        plain = passive_top.pair_metrics(str(fixture), metadata, [('A', 'B')], ground=[])
        self.assertNotIn('L[A,B]|ct_open', next(v for f, v in plain.items() if f > 0))

    def test_singular_point_is_skipped(self):
        import emx_adapter
        network = dict(reference_ohms=50.0, port_count=2,
                       rows=[dict(frequency_hz=1e9, s=[[1 + 0j, 0j], [0j, 1 + 0j]]),
                             dict(frequency_hz=2e9, s=[[0.5 + 0.1j, 0.1j], [0.1j, 0.5 + 0.1j]])])
        ports = dict(signals=['A', 'B'], grounds=[], protocol='fixed_ground_pins', terminals=[dict(name='A'), dict(name='B')])
        summary = emx_adapter.summarize_network(network, ports, [dict(key='L[A,B]', metric='L', pins=['A', 'B'])])
        first, second = summary['samples']
        self.assertIn('skipped', first)
        self.assertTrue(first['untrusted'])
        self.assertIsNone(first['pin_metrics']['L[A,B]'])
        self.assertIsNotNone(second['pin_metrics']['L[A,B]'])
        self.assertIn('cond_open_z', second)


class PinAnnotationTests(unittest.TestCase):
    """Pin-purpose shapes and labels are written into the right passive top level only (native step)."""
    def test_refuses_another_passive(self):
        out = flux_api.generate_assembly(assembly(), TECH)
        with self.assertRaisesRegex(ValueError, 'not this assembly'):
            passive_top.annotate_pins(dict(library='L', cell='C', geometry_hash='0' * 64), out, None)


class SingularMetricTests(unittest.TestCase):
    """Singular reductions, untrusted points and the coil outline field."""
    def test_singular_ground_reduction_is_untrusted(self):
        import tempfile
        # Three ports; I + S singular (S = -I): the CT-grounded reduction cannot be formed.
        lines = ['# GHz S RI R 50']
        for f in (1.0, 2.0):
            values = []
            for i in range(3):
                for j in range(3):
                    values += ['-1' if i == j else '0', '0']
            lines.append('%g %s' % (f, ' '.join(values)))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'x.s3p'
            path.write_text('\n'.join(lines) + '\n')
            metadata = dict(ports=[dict(name='A'), dict(name='B'), dict(name='C', leg='CTAP')], grounds=[],
                            ground_protocol='fixed_ground_pins')
            rows = passive_top.pair_metrics(str(path), metadata, [('A', 'B')])
        for value in rows.values():
            self.assertTrue(value['untrusted'])
            self.assertIsNone(value['L[A,B]'])
            self.assertIn('skipped', value)

    def test_campaign_skips_untrusted_points(self):
        import emx_campaign
        summary = dict(samples=[dict(frequency_hz=1e9, windings=dict(L=dict(inductance_h=1e-9, q=5.0)), untrusted=True,
                                     cond_open_z=1e4),
                                dict(frequency_hz=2e9, windings=dict(L=dict(inductance_h=1e-9, q=9.0)), untrusted=False,
                                     cond_open_z=10.0)])
        rows = emx_campaign._metrics(summary)
        self.assertNotIn('L', rows[0])
        self.assertTrue(rows[0]['untrusted'])
        self.assertEqual(rows[1]['Q'], 9.0)

    def test_coil_bounds_exclude_legs_and_leads(self):
        out = flux_api.generate_assembly(assembly(), TECH)
        tank = out['instances'][0]
        self.assertEqual(tank['coil_bounds'][1][1] < tank['bounds'][1][1], True)      # the CT lead is not the coil
        self.assertEqual(tank['coil_bounds'][0][1] > tank['bounds'][0][1], True)      # nor are the legs


class KeepoutSpacingTests(unittest.TestCase):
    """No stub overhang beside a narrower leg; passive-to-active spacing checked on the union."""
    def test_keepout_spacing(self):
        rules = {layer['name']: layer for layer in TECH['layers']}
        keep = {'layer': 'M9', 'bbox': [[20.0, -104.3], [31.872, -100.3]], 'name': 'B3'}
        def run(polys):
            shapes = [dict(layer='M9', points=p, instance='L', part='body') for p in polys]
            return [e['code'] for e in passive_top.check_constraints([], shapes, [], dict(keepouts=[keep], _rules=rules), 0.005)[0]]
        space = rules['M9']['min_spacing']                                   # bar top edge is y = -100.3
        top = lambda gap: -100.3 + gap
        overhang = [[29.0, top(space - 0.2)], [31.0, top(space - 0.2)], [31.0, -80.0], [29.0, -80.0]]
        self.assertIn('assembly_keepout_spacing', run([overhang]))            # 0.2 um short of the spacing rule
        near = [[20.0, -100.2], [31.0, -100.2], [31.0, -90.0], [20.0, -90.0]]
        self.assertIn('assembly_keepout_spacing', run([near]))               # 0.10 um
        self.assertNotIn('assembly_keepout_spacing', run([[[29.0, top(space)], [31.0, top(space)], [31.0, -80.0], [29.0, -80.0]]]))
        # A gap a second Passive shape covers is no gap (the union touches the bar inside a landing).
        leg = [[20.0, -120.0], [29.0, -120.0], [29.0, -94.0], [20.0, -94.0]]
        fill = [[20.0, top(space - 0.2)], [29.0, top(space - 0.2)], [29.0, -80.0], [20.0, -80.0]]
        self.assertNotIn('assembly_keepout_spacing', run([leg, fill]))

    def test_narrower_leg_has_no_overhang(self):
        data = assembly(ring=None)
        data['instances'] = data['instances'][:1]
        data['instances'][0]['legs'] = {'L1': {'path': [[-15.0, -90.0], [-15.0, -163.0]], 'width': 6.0},
                                        'L2': {'path': [[15.0, -90.0], [15.0, -163.0]], 'width': 6.0}}
        data['instances'][0]['leg_pins'] = {'L1': [{'name': 'P', 'at_top': [-15.0, -160.0], 'bbox_top': [[-18.0, -162.0], [-12.0, -158.0]]}],
                                            'L2': [{'name': 'N', 'at_top': [15.0, -160.0], 'bbox_top': [[12.0, -162.0], [18.0, -158.0]]}]}
        out = flux_api.generate_assembly(data, TECH)
        self.assertTrue(out['ok'], out['errors'])
        coil_bottom = out['instances'][0]['coil_bounds'][0][1]
        for poly in out['geometry']['polygons']:
            if poly.get('feature') == 'leg_stub':
                self.assertGreaterEqual(min(p[1] for p in poly['points']), coil_bottom - 1e-6)   # inside the coil only
            if poly.get('feature') == 'leg_transition':
                xs = [p[0] for p in poly['points']]
                self.assertAlmostEqual(max(xs) - min(xs), 6.0)                               # as wide as the leg



class LegGeometryTests(unittest.TestCase):
    """coil_bounds is the winding outline; leg width rules."""
    def test_coil_bounds_for_each_variant(self):
        cases = [
            {'model': 'differential_inductor', 'parameters': {'turns': 2, 'center_tap': True}},
            {'model': 'differential_inductor', 'parameters': {'turns': 3, 'center_tap': False, 'inner_diameter': 90}}]
        for design in cases:
            design['parameters'].update(pgs_enabled=False, ring_enabled=False)
            tech = TECH
            with self.subTest(design=design['model'], turns=design['parameters']['turns']):
                single = flux_api.generate(design, tech)
                self.assertTrue(single['ok'], single['errors'])
                e = single['metrics']['body_extent']
                out = flux_api.generate_assembly({'instances': [{'name': 'M', 'design': design, 'origin': [10, 20], 'orientation': 'R90'}]}, tech)
                self.assertTrue(out['ok'], out['errors'])
                cb = out['instances'][0]['coil_bounds']
                for got, want in zip(sum(cb, []), [10 - e, 20 - e, 10 + e, 20 + e]):
                    self.assertAlmostEqual(got, want, places=6)
                self.assertNotEqual(cb, out['instances'][0]['bounds'])
                # Every winding vertex lies inside it; terminal leads reach outside.
                pts = [p for poly in out['geometry']['polygons'] if poly.get('feature') in ('symmetric_half_turn', 'winding_quadrant',
                                                                                             'winding_turn') for p in poly['points']]
                self.assertTrue(all(cb[0][0] - 1e-6 <= x <= cb[1][0] + 1e-6 and cb[0][1] - 1e-6 <= y <= cb[1][1] + 1e-6 for x, y in pts))

    def test_leg_below_the_pdk_minimum_width(self):
        data = assembly(ring=None)
        data['instances'] = data['instances'][:1]
        data['instances'][0]['legs'] = {'L1': {'path': [[-15.0, -85.0], [-15.0, -163.0]], 'width': 0.2}}
        data['instances'][0]['leg_pins'] = {'L1': [{'name': 'P', 'from_root_um': 50, 'length': 1}]}
        data['instances'][0]['design']['parameters']['rule_policy'] = 'warn'
        out = flux_api.generate_assembly(data, TECH)
        self.assertIn('assembly_leg_width', [e['code'] for e in out['errors']])


class RingStubKeepoutTests(unittest.TestCase):
    """A narrow keep-out (kind ring_stub) is not width-checked; overlap and spacing still are."""
    def test_ring_stub(self):
        rules = {layer['name']: layer for layer in TECH['layers']}
        stub = {'layer': 'M9', 'bbox': [[-143.0, -100.35], [-133.0, -99.35]], 'name': 'VDD end', 'kind': 'ring_stub'}
        def codes(points):
            shapes = [dict(layer='M9', points=points, instance='L', part='body')] if points else []
            return [e['code'] for e in passive_top.check_constraints([], shapes, [], dict(keepouts=[stub], _rules=rules), 0.005)[0]]
        self.assertEqual(codes(None), [])                                             # 1 um wide: no width error
        near = -133.0 + rules['M9']['min_spacing'] - 0.3                          # 0.3 um short of the spacing rule
        self.assertIn('assembly_keepout_spacing', codes([[near, -110.0], [-120.0, -110.0], [-120.0, -90.0], [near, -90.0]]))
        self.assertIn('assembly_keepout', codes([[-140.0, -101.0], [-135.0, -101.0], [-135.0, -99.0], [-140.0, -99.0]]))
