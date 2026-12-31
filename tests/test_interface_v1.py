"""vco.interface.v1 draft: Flux reads Active / TOP fields and writes only the passive section."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
import interface_v1
import ds_compat

TECH = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_d.json').read_text())
TANK = {'model': 'differential_inductor',
        'parameters': {'turns': 2, 'inner_diameter': 120, 'width': 10, 'spacing': 3, 'leg_length': 80,
                       'terminal_gap': 20, 'center_tap': True, 'tap_lead': 'routed',
                       'pgs_enabled': False, 'ring_enabled': False}}
TAIL = {'model': 'differential_inductor',
        'parameters': {'turns': 1, 'inner_diameter': 60, 'width': 6, 'spacing': 3, 'leg_length': 40,
                       'terminal_gap': 12, 'center_tap': False, 'pgs_enabled': False, 'ring_enabled': False}}
# Placement that puts the tail's L1 at +x, where the Active points below expect it, and the process name of the file.
TAIL_ORIENTATION = 'R180'
TOP_TECHNOLOGY = 'generic_d'


def fake_nport(out, **extra):
    """nport metadata as nport_metadata writes it, with a solver record that meets the policy."""
    import passive_top
    em = out['em']
    argv = ['emx', '<run>/layout.gds', 'CELL', 'proc'] + ['--bottom=' + n for n in em['bottom']]
    argv += ['--uniform-sources'] if em['bottom'] else []
    solver = dict(process_sha256='p', layer_map_sha256='m', emx_sha256='e', strmout_sha256='s', tool_version='EMX 5.7',
                  argv=argv, frequencies_hz=[1e9], definitions=[], gds_sha256='g')
    solver_fingerprint = passive_top.digest(solver)
    out_nport = dict(assembly_hash=out['geometry_hash'], ring_hash=out['ring_hash'], ports=[dict(name=n) for n in em['signals']],
                     inputs_fingerprint=out['em_fingerprint'], solver=solver, solver_fingerprint=solver_fingerprint,
                     fingerprint=passive_top.combined_fingerprint(out['em_fingerprint'], solver_fingerprint),
                     reference=out['reference'], interface_sections=out.get('interface_sections'),
                     em_dep_hash=out.get('em_dep_hash'))
    out_nport.update(extra)
    return out_nport


def present_flux(iface):
    """hier's Flux hook answered by THIS Flux (hier otherwise runs its pinned Flux revision, whose EM_DEP_VERSION may
    differ from the one under test)."""
    import interface_v1 as _iv
    try:
        return dict(status='ok', revision='under-test', em_dep_hash=_iv.em_dependency_hash(iface), em_dep_version=_iv.EM_DEP_VERSION)
    except Exception as exc:          # noqa: BLE001
        return dict(status='unavailable', reason=str(exc))


def hier_call(fn, iface):
    import inspect
    return fn(iface, flux=present_flux) if 'flux' in inspect.signature(fn).parameters else fn(iface)


def interface():
    # Passive_TOP is placed at (100, 50) in the TOP: every TOP coordinate is shifted by it.
    def top(x, y):
        return [x + 100, y + 50]
    return {
        'schema': 'vco.interface.v1', 'revision': 4,
        'top': {'cell': 'TOYVCO', 'library': 'LIB', 'technology': TOP_TECHNOLOGY, 'grid': 0.005, 'units': 'um'},
        'active': {'owner': 'layout-gen', 'revision': 2, 'cell': 'TOYVCO_ACTIVE',
                   # leg rules of the PDK, as live interfaces carry them (no built-in default any more)
                   'layer_rules': {'leg_layers': ['M9'], 'leg_shadow_layers': ['M1', 'M2', 'M3', 'M4', 'M5', 'M6', 'M7']}, 'bbox': [top(-60, -230), top(60, -170)],
                   'connection_points': [
                       {'name': 'TANK_P__B0', 'net': 'TANK_P', 'layer': 'M9', 'at': top(-15, -103), 'magnet': 'IND_TANK', 'leg': 'L1'},
                       {'name': 'TANK_P__GM', 'net': 'TANK_P', 'layer': 'M9', 'at': top(-15, -190), 'magnet': 'IND_TANK', 'leg': 'L1',
                        'pin_length_um': 2},
                       {'name': 'TANK_N__B0', 'net': 'TANK_N', 'layer': 'M9', 'at': top(15, -103), 'magnet': 'IND_TANK', 'leg': 'L2'},
                       {'name': 'TANK_N__GM', 'net': 'TANK_N', 'layer': 'M9', 'at': top(15, -190), 'magnet': 'IND_TANK', 'leg': 'L2',
                        'pin_length_um': 2, 'min_leg_width_um': 8},
                       {'name': 'TAP__CT', 'net': 'TAP', 'layer': 'M7', 'at': top(0, 160), 'magnet': 'IND_TANK', 'leg': 'CTAP'},
                       {'name': 'SN__GM', 'net': 'SN', 'layer': 'M9', 'at': top(9, 340), 'magnet': 'IND_TAIL', 'leg': 'L1'},
                       {'name': 'SN__VSS', 'net': 'VSS', 'layer': 'M9', 'at': top(-9, 340), 'magnet': 'IND_TAIL', 'leg': 'L2'}],
                   'legs': [{'magnet': 'IND_TANK', 'leg': 'L1', 'min_length_um': 100, 'min_width_um': 6}],
                   'leg_gaps': [{'magnet': 'IND_TANK', 'legs': ['L1', 'L2'], 'min_gap_um': 15}]},
        'top_assembly': {'owner': 'layout-gen', 'passive_origin': [100, 50], 'passive_orientation': 'R0',
                         'gnd_ring': {'outer': [top(-170, -260), top(170, 380)], 'width': 10, 'layer': 'M9', 'pin': 'GND_RING'}},
        'passive': {'owner': 'flux', 'revision': 1, 'cell': 'TOYVCO_PASSIVE',
                    'magnets': [{'name': 'IND_TANK', 'design': copy.deepcopy(TANK), 'origin': [0, 0], 'orientation': 'R0'},
                                {'name': 'IND_TAIL', 'design': copy.deepcopy(TAIL), 'origin': [0, 260], 'orientation': TAIL_ORIENTATION}]}}


class InterfaceTests(unittest.TestCase):
    def test_read_connection_points_in_passive_frame(self):
        points = interface_v1.read_connection_points(interface())
        self.assertEqual(points['IND_TANK']['L1'][0], {'name': 'TANK_P__B0', 'at_top': [-15.0, -103.0], 'length': 1.0, 'layer': 'M9'})
        self.assertEqual(points['IND_TAIL']['L2'][0]['at_top'], [-9.0, 340.0])
        self.assertEqual(interface_v1.ring(interface())['outer'], [[-170.0, -260.0], [170.0, 380.0]])

    def test_round_trip(self):
        iface = interface()
        assembly = interface_v1.assembly_from_interface(iface)
        out = flux_api.generate_assembly(assembly, TECH)
        self.assertTrue(out['ok'], out['errors'])
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['TANK_P__GM']['center'][1], -190.0)       # leg extended to reach the gm point
        self.assertTrue(out['instances'][0]['leg_extension']['extended'])
        self.assertEqual(interface_v1.check_constraints(iface, out), [])
        written = interface_v1.write_passive(iface, out)
        for key in ('active', 'top', 'top_assembly', 'schema', 'revision'):
            self.assertEqual(written[key], iface[key])
        passive = written['passive']
        self.assertEqual(passive['revision'], 2)
        self.assertEqual(passive['assembly_hash'], out['geometry_hash'])
        self.assertEqual([m['geometry_hash'] for m in passive['magnets']], [r['geometry_hash'] for r in out['instances']])
        self.assertEqual(passive['port_order'][:2], ['TANK_P__B0', 'TANK_P__GM'])
        self.assertEqual(interface_v1.em_status(written), 'missing')
        nport = fake_nport(out, touchstone='x.s7p',
                     ports=[dict(name=n) for n in out['ports']['signals']], reference=out['reference'])
        written = interface_v1.write_passive(written, out, nport)
        self.assertEqual(interface_v1.em_status(written), 'current')
        changed = copy.deepcopy(written)
        changed['top_assembly']['gnd_ring']['width'] = 12
        self.assertEqual(interface_v1.em_status(changed), 'stale')
        # A redesign of the passive part keeps the stored nport but marks it stale.
        redo = flux_api.generate_assembly(interface_v1.assembly_from_interface(
            written, designs={'IND_TAIL': dict(TAIL, parameters=dict(TAIL['parameters'], leg_length=45))}), TECH)
        self.assertTrue(redo['ok'], redo['errors'])
        again = interface_v1.write_passive(written, redo)
        self.assertEqual(interface_v1.em_status(again), 'stale')
        with self.assertRaises(ValueError):
            interface_v1.write_passive(written, redo, nport)

    def test_constraints(self):
        iface = interface()
        iface['active']['legs'][0]['min_length_um'] = 500
        iface['active']['legs'][0]['min_width_um'] = 12
        iface['active']['leg_gaps'][0]['min_gap_um'] = 40
        asm = interface_v1.assembly_from_interface(iface)
        self.assertEqual(asm['constraints']['leg_layers'], ['M9'])
        self.assertIn({'magnet': 'IND_TANK', 'leg': 'L1', 'min_width_um': 12.0}, asm['constraints']['min_leg_width'])
        out = flux_api.generate_assembly(asm, TECH)
        self.assertIn('assembly_min_leg_width', [e['code'] for e in out['errors']])     # the assembly refuses it
        asm.pop('constraints')
        out = flux_api.generate_assembly(asm, TECH)
        codes = sorted(p['code'] for p in interface_v1.check_constraints(iface, out))
        self.assertEqual(codes, ['interface_leg_gap', 'interface_leg_narrow', 'interface_leg_short'])

    def test_keepouts_in_top_frame(self):
        iface = interface()
        # An Active M9 structure on the tank's L1 leg (TOP frame: Passive_TOP sits at (100, 50)).
        iface['active']['keepouts'] = [{'layer': 'M9', 'bbox': [[80, -70], [90, -60]], 'name': 'X'}]
        asm = interface_v1.assembly_from_interface(iface)
        self.assertEqual(asm['constraints']['keepouts'][0]['bbox'], [[-20.0, -120.0], [-10.0, -110.0]])
        out = flux_api.generate_assembly(asm, TECH)
        self.assertIn('assembly_keepout', [e['code'] for e in out['errors']])

    def test_rejects(self):
        with self.assertRaises(ValueError):
            interface_v1.read_connection_points({'schema': 'other'})
        iface = interface()
        iface['active']['connection_points'][0]['magnet'] = 'IND_HEAD'
        with self.assertRaises(ValueError):
            interface_v1.assembly_from_interface(iface)


if __name__ == '__main__':
    unittest.main()


class InterfaceRulesTests(unittest.TestCase):
    def test_at_is_the_pin_centre_and_pin_length_is_along_the_leg(self):
        iface = interface()
        point = iface['active']['connection_points'][1]           # TANK_P__GM at TOP (85, -140), pin_length_um 2
        point['pin_length_um'] = 3.0
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertTrue(out['ok'], out['errors'])
        pin = next(p for p in out['pins'] if p['name'] == 'TANK_P__GM')
        self.assertEqual(pin['center'], [-15.0, -190.0])           # TOP (85, -140) - Passive_TOP origin (100, 50)
        (x0, y0), (x1, y1) = pin['bbox']
        self.assertAlmostEqual(y1 - y0, 3.0)                       # along the (vertical) leg
        self.assertAlmostEqual(x1 - x0, 10.0)                      # across: the leg width

    def test_two_rings_and_em_status(self):
        iface = interface()
        def top(x, y):
            return [float(x + 100), float(y + 50)]       # the layout generator writes floats (the hash keeps ints as ints)
        iface['top_assembly']['gnd_ring'] = {'outer': [top(-133, -280), top(133, 394)], 'width': 20, 'layer': 'AP'}
        iface['top_assembly']['vdd_ring'] = {'outer': [top(-133, -280), top(133, 394)], 'width': 10, 'layer': 'M9'}
        self.assertEqual([r['role'] for r in interface_v1.rings(iface)], ['gnd', 'vdd_ac_ground'])
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['em']['grounds'], ['GND_RING'])        # contract mode: one ring return
        nport = fake_nport(out)
        written = interface_v1.write_passive(iface, out, nport)
        self.assertEqual(interface_v1.em_status(written), 'current')
        changed = copy.deepcopy(written)
        changed['top_assembly']['vdd_ring']['width'] = 12
        self.assertEqual(interface_v1.em_status(changed), 'stale')
        # Sub-grid noise does not change any hash.
        noisy = copy.deepcopy(written)
        noisy['top_assembly']['vdd_ring']['outer'][0][0] += 0.0004
        self.assertEqual(interface_v1.em_status(noisy), 'current')


class ReviewAContractTests(unittest.TestCase):
    """layer, 2-D landing and the declared port set."""
    def test_layer_and_offset_are_checked(self):
        iface = interface()
        iface['active']['connection_points'][0]['layer'] = 'M8'
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertIn('assembly_point_layer', [e['code'] for e in out['errors']])
        iface = interface()
        iface['active']['connection_points'][0]['at'][0] += 2.0           # 2 um across the leg
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertIn('assembly_pin_moved', [e['code'] for e in out['errors']])

    def test_undeclared_default_pins_are_not_ports(self):
        iface = interface()
        iface['active']['connection_points'] = [p for p in iface['active']['connection_points'] if p['leg'] != 'CTAP']
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertTrue(out['ok'], out['errors'])
        names = [p['name'] for p in out['pins']]
        self.assertNotIn('CTAP', names)
        self.assertEqual(out['ports']['signals'], [p['name'] for p in iface['active']['connection_points']])
        self.assertEqual(out['instances'][0]['no_connect'], ['CTAP'])
        self.assertTrue(out['instances'][0]['center_tap'])
        self.assertFalse(out['instances'][1]['center_tap'])

    def test_contract_points_land_from_below(self):
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(interface()), TECH)
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['TANK_P__B0']['access_direction'], 'internal')
        self.assertEqual(out['options']['reference'], 'local')
        self.assertEqual(out['constraints']['leg_layers'], ['M9'])


class ReviewAFingerprintTests(unittest.TestCase):
    """an nport is current only for the exact EM inputs it was extracted from."""
    def setUp(self):
        self.iface = interface()
        self.out = flux_api.generate_assembly(interface_v1.assembly_from_interface(self.iface), TECH)
        self.assertTrue(self.out['ok'], self.out['errors'])
        self.nport = fake_nport(self.out)
        self.written = interface_v1.write_passive(self.iface, self.out, self.nport)
        self.assertEqual(interface_v1.em_status(self.written), 'current')

    def test_changed_magnet_width(self):
        designs = {'IND_TAIL': dict(TAIL, parameters=dict(TAIL['parameters'], leg_length=45))}
        new = flux_api.generate_assembly(interface_v1.assembly_from_interface(self.written, designs=designs), TECH)
        self.assertTrue(new['ok'], new['errors'])
        with self.assertRaises(ValueError):
            interface_v1.write_passive(self.written, new, dict(self.nport, assembly_hash=new['geometry_hash']))
        self.assertEqual(interface_v1.em_status(interface_v1.write_passive(self.written, new)), 'stale')

    def test_moved_connection_point(self):
        moved = copy.deepcopy(self.written)
        moved['active']['connection_points'][0]['at'][1] -= 5.0          # along the leg: still a valid point
        self.assertEqual(interface_v1.em_status(moved), 'stale')
        new = flux_api.generate_assembly(interface_v1.assembly_from_interface(moved), TECH)
        self.assertTrue(new['ok'], new['errors'])
        with self.assertRaises(ValueError):
            interface_v1.write_passive(moved, new, dict(self.nport, assembly_hash=new['geometry_hash']))
        with self.assertRaises(ValueError):                              # a result built from other points
            interface_v1.write_passive(moved, self.out)

    def test_changed_reference(self):
        new = flux_api.generate_assembly(interface_v1.assembly_from_interface(self.written, options={'reference': 'fixed'}), TECH)
        self.assertTrue(new['ok'], new['errors'])
        self.assertEqual(new['geometry_hash'], self.out['geometry_hash'])
        self.assertNotEqual(new['em_fingerprint'], self.out['em_fingerprint'])
        with self.assertRaises(ValueError):
            interface_v1.write_passive(self.written, new, self.nport)
        self.assertEqual(interface_v1.em_status(interface_v1.write_passive(self.written, new)), 'stale')

    def test_job_fingerprint_uses_the_written_files(self):
        import tempfile
        import emx_adapter
        import passive_top
        out = self.out
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / 'geometry.json').write_text(json.dumps(dict(ok=True, geometry=out['geometry'], warnings=[])))
            (folder / 'em_geometry.json').write_text(json.dumps(out['em']['geometry']))
            ports = emx_adapter.port_contract(out['em']['geometry'], passive_top.emx_overrides(out))
            job = dict(ports=ports, assembly=dict(passive_geometry_file=str(folder / 'geometry.json'),
                                                  em_geometry_file=str(folder / 'em_geometry.json'),
                                                  passive_oa_hash=out['oa_geometry_sha256'],
                                                  em_hash=passive_top.raw_digest(out['em']['geometry'])))
            self.assertEqual(passive_top.job_fingerprint(job, out)[0], out['em_fingerprint'])
            other = copy.deepcopy(out['geometry'])
            other['polygons'][0]['points'][0][0] += 1.0                  # an older / different OA geometry
            (folder / 'geometry.json').write_text(json.dumps(dict(ok=True, geometry=other, warnings=[])))
            with self.assertRaises(ValueError):
                passive_top.job_fingerprint(job, out)
            job['assembly']['passive_oa_hash'] = passive_top.raw_digest(other)
            self.assertNotEqual(passive_top.job_fingerprint(job, out)[0], out['em_fingerprint'])


class FinalSchemaTests(unittest.TestCase):
    """vco.interface.v1 as finalised by the layout generator: x_span_um / root_box / farthest_point_y_um, path_um, bbox."""
    def test_straight_and_polyline_legs(self):
        iface = interface()
        def top(x, y):
            return [x + 100, y + 50]
        iface['active']['legs'] = [
            {'magnet': 'IND_TANK', 'leg': 'L1', 'min_length_um': 100, 'min_width_um': 11.16, 'x_span_um': [top(-22, 0)[0], top(-10, 0)[0]],
             'direction': 'down', 'root_box': [top(-20, -83), top(-10, -78)], 'farthest_point_y_um': top(0, -195)[1]},
            {'magnet': 'IND_TAIL', 'leg': 'L2', 'min_width_um': 3.96,
             'path_um': [top(-9, 296), top(-9, 305), top(-30, 305), top(-30, 345)]}]
        for point in iface['active']['connection_points']:
            if point['name'] == 'TANK_P__B0':
                point.update(at=top(-16, -103), bbox=[top(-22, -105), top(-10, -101)])
            if point['name'] == 'TANK_P__GM':
                point.update(at=top(-16, -190), bbox=[top(-22, -195), top(-10, -185)])
            if point['name'] == 'SN__VSS':
                point.update(at=top(-30, 340), bbox=[top(-33, 338), top(-27, 342)])
        overrides = interface_v1.leg_overrides(iface, 'IND_TANK')
        self.assertEqual(overrides['L1']['path'], [[-16.0, -78.0], [-16.0, -195.0]])
        self.assertEqual(overrides['L1']['width'], 12.0)
        self.assertEqual(interface_v1.leg_overrides(iface, 'IND_TAIL')['L2']['path'][-1], [-30.0, 345.0])
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertTrue(out['ok'], out['errors'])
        pins = {p['name']: p for p in out['pins']}
        self.assertEqual(pins['TANK_P__GM']['bbox'], [[-22.0, -195.0], [-10.0, -185.0]])
        self.assertEqual(pins['SN__VSS']['bbox'], [[-33.0, 338.0], [-27.0, 342.0]])
        legs = {(i['name'], l['leg']): l for i in out['instances'] for l in i['legs']}
        self.assertEqual(legs[('IND_TANK', 'L1')]['width'], 12.0)
        self.assertEqual(legs[('IND_TAIL', 'L2')]['free_end'], [-30.0, 345.0])
        self.assertEqual(interface_v1.check_constraints(iface, out), [])


class PgsRiserTests(unittest.TestCase):
    """Contract 15(b): PGS_GND lead on M2 along the main coil axis to the GND ring landing strip."""
    def iface(self):
        iface = interface()
        def top(x, y):
            return [x + 100, y + 50]
        iface['passive']['magnets'][0]['design'] = dict(TANK, parameters=dict(TANK['parameters'], pgs_enabled=True, pgs_extent=75))
        iface['top_assembly']['gnd_ring'] = {'outer': [top(-133, -280), top(133, 394)], 'inner': [top(-113, -260), top(113, 374)],
                                             'width': 20, 'layer': 'AP'}
        iface['top_assembly']['vss_landing'] = {'landing_strip_um': 8.0}
        # No pgs_ground and no PGS_GND point: the fallback rule (lead along the axis to the landing strip).
        return iface

    def test_lead_to_the_landing_strip(self):
        iface = self.iface()
        asm = interface_v1.assembly_from_interface(iface)
        self.assertEqual(asm['instances'][0]['pgs_riser'], {'to': [0.0, 366.0], 'layer': 'M2', 'width': 2.0, 'pin_length': 2.0})
        asm['instances'] = asm['instances'][:1]                  # the tail of this toy sits on the axis
        out = flux_api.generate_assembly(asm, TECH)
        self.assertTrue(out['ok'], out['errors'])
        pgs = [p for p in out['pins'] if p['name'] == 'PGS_GND']
        self.assertEqual(pgs[0]['layer'], 'M2')
        self.assertEqual(pgs[0]['bbox'], [[-1.0, 364.0], [1.0, 366.0]])
        self.assertEqual(out['instances'][0]['pgs_riser']['end'], [0.0, 366.0])
        lead = [p for p in out['geometry']['polygons'] if p.get('feature') == 'pgs_riser']
        self.assertEqual(len(lead), 1)
        self.assertEqual(lead[0]['layer'], 'M2')
        self.assertTrue(any(v['lower'] == 'M1' and v['upper'] == 'M2' for v in out['geometry']['vias']))
        # In EM the lead end carries the GND ring label (tied to the ring with the PGS).
        self.assertIn(('GND_RING', 'M2'), [(p['name'], p['layer']) for p in out['em']['ports']])

    def test_lead_straight_sideways_to_a_pin_beside_the_coil(self):
        iface = self.iface()
        iface['passive']['magnets'][0].update(origin=[0.0, 0.0], orientation='R0')
        frame = interface_v1._frame(iface)
        for side in (1, -1):
            box = [frame.point(p) for p in ([min(side * 111, side * 113), -0.5], [max(side * 111, side * 113), 0.5])]
            stack = [frame.point(p) for p in ([min(side * 113, side * 120), -3], [max(side * 113, side * 120), 3])]
            iface['top_assembly']['pgs_ground'] = dict(pins=[box], pin_layer='M2', stack=[dict(layer='M2', bbox=stack)])
            asm = interface_v1.assembly_from_interface(iface)
            asm['instances'] = asm['instances'][:1]
            spec = asm['instances'][0]['pgs_riser']
            self.assertEqual((spec['to'], spec['width']), ([side * 113.0, 0.0], 6))
            out = flux_api.generate_assembly(asm, TECH)
            self.assertTrue(out['ok'], out['errors'])
            riser = out['instances'][0]['pgs_riser']
            self.assertEqual(riser['route'], [[0.0, 0.0], [side * 113.0, 0.0]])
            pin, = [p for p in out['pins'] if p['name'] == 'PGS_GND']
            self.assertEqual(pin['bbox'], [[min(side * 111, side * 113), -0.5], [max(side * 111, side * 113), 0.5]])
            self.assertIn(('GND_RING', 'M2'), [(p['name'], p['layer']) for p in out['em']['ports']])

    def test_lead_conflicts(self):
        asm = interface_v1.assembly_from_interface(self.iface())
        out = flux_api.generate_assembly(asm, TECH)              # the tail coil sits on the axis: M2 is free there,
        self.assertTrue(out['ok'], out['errors'])                 # but an Active keep-out on M2 is not
        asm['constraints'] = dict(asm['constraints'], keepouts=[{'layer': 'M2', 'bbox': [[-10, 200], [10, 210]], 'name': 'BUS'}])
        out = flux_api.generate_assembly(asm, TECH)
        self.assertIn('assembly_keepout', [e['code'] for e in out['errors']])
        asm = interface_v1.assembly_from_interface(self.iface())
        asm['instances'][0]['design']['parameters']['pgs_enabled'] = False
        out = flux_api.generate_assembly(asm, TECH)
        self.assertIn('assembly_pgs_riser', [e['code'] for e in out['errors']])


class ReviewBTests(unittest.TestCase):
    """solver record in the fingerprint; ring_hash by the interface definition."""
    def setUp(self):
        self.iface = interface()
        self.out = flux_api.generate_assembly(interface_v1.assembly_from_interface(self.iface), TECH)
        self.assertTrue(self.out['ok'], self.out['errors'])

    def test_solver_policy_and_integrity(self):
        import passive_top
        nport = fake_nport(self.out)
        written = interface_v1.write_passive(self.iface, self.out, nport)
        self.assertEqual(interface_v1.em_status(written), 'current')
        # A solve without --uniform-sources (internal ports present) is refused.
        bad = copy.deepcopy(nport)
        bad['solver']['argv'] = [a for a in bad['solver']['argv'] if a != '--uniform-sources']
        bad['solver_fingerprint'] = passive_top.digest(bad['solver'])
        bad['fingerprint'] = passive_top.combined_fingerprint(bad['inputs_fingerprint'], bad['solver_fingerprint'])
        with self.assertRaises(ValueError):
            interface_v1.write_passive(self.iface, self.out, bad)
        # An edited solver record (other process file) no longer matches its fingerprints.
        tampered = copy.deepcopy(written)
        tampered['passive']['em']['solver']['process_sha256'] = 'other'
        self.assertEqual(interface_v1.em_status(tampered), 'stale')
        self.assertEqual(interface_v1.em_status(written, expected_solver={'process_sha256': 'p'}), 'current')
        self.assertEqual(interface_v1.em_status(written, expected_solver={'process_sha256': 'q'}), 'stale')
        self.assertEqual(interface_v1.em_status(written, expected_solver={'frequencies_hz': [2e9]}), 'stale')

    def test_explicit_nonuniform_full_grid_requires_trusted_main_and_companion(self):
        import passive_top
        iface = copy.deepcopy(self.iface)
        iface['passive']['em_spec'] = dict(f_min_hz=1e9, f0_hz=2e9, f_max_hz=3e9, harmonics=7)
        nport = fake_nport(self.out)
        solver = nport['solver']
        solver['argv'].remove('--uniform-sources')
        solver['frequencies_hz'] = [1e9, 2e9, 3e9, 21e9]
        nport['solver_fingerprint'] = passive_top.digest(solver)
        nport['fingerprint'] = passive_top.combined_fingerprint(nport['inputs_fingerprint'], nport['solver_fingerprint'])
        settings = dict(uniform_sources=False, frequencies_hz=solver['frequencies_hz'])
        attempt = dict(tier='S0', status='trusted', main=dict(settings=settings),
                       companion=dict(settings=copy.deepcopy(settings)))
        nport['numerics_selection'] = dict(selected='S0', status='trusted', band_hz=[1e9, 3e9],
                                           f0_hz=2e9, harmonics=7, attempts=[attempt])
        published = interface_v1.write_passive(iface, self.out, nport)
        self.assertEqual(interface_v1.em_status(published), 'current')
        for change in (dict(uniform_sources=True), dict(frequencies_hz=[1e9])):
            broken = copy.deepcopy(nport)
            broken['numerics_selection']['attempts'][0]['companion']['settings'].update(change)
            with self.assertRaisesRegex(ValueError, 'uniform-sources'):
                interface_v1.write_passive(iface, self.out, broken)
        broken = copy.deepcopy(published)
        broken['passive']['em']['numerics_selection']['quick'] = True
        self.assertEqual(interface_v1.em_status(broken), 'stale')

    def test_ring_hash_is_the_interface_definition(self):
        import passive_top
        iface = copy.deepcopy(self.iface)
        iface['top_assembly']['gnd_ring'] = {'outer': [[-33.0, -230.0], [233.0, 444.0]], 'width': 20.0, 'layer': 'AP',
                                             'net': 'VSS', 'pin': 'GND_RING', 'rule': 'text is hashed too'}
        iface['top_assembly']['ring_hash'] = passive_top.digest({'gnd_ring': iface['top_assembly']['gnd_ring'], 'vdd_ring': None})
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        written = interface_v1.write_passive(iface, out, fake_nport(out))
        self.assertEqual(written['passive']['em']['ring_hash'], iface['top_assembly']['ring_hash'])
        self.assertEqual(interface_v1.em_status(written), 'current')
        hier = ds_compat.shared_hier()
        self.assertEqual(hier_call(hier.em_status, written), 'current')            # the downstream rule
        changed = copy.deepcopy(written)
        changed['top_assembly']['gnd_ring']['width'] = 22.0
        changed['top_assembly']['ring_hash'] = hier.section_hash({'gnd_ring': changed['top_assembly']['gnd_ring'],
                                                                   'vdd_ring': None})
        self.assertEqual(hier_call(hier.em_status, changed), interface_v1.em_status(changed))
        self.assertEqual(interface_v1.em_status(changed), 'stale')

    def test_bottom_option_is_managed_and_gds_hash_ignores_dates(self):
        import emx_adapter
        import passive_top
        import tempfile
        import struct
        with self.assertRaises(ValueError):
            emx_adapter.resolve_settings(dict(options_text='--bottom=*'))
        def record(kind, datatype, data=b''):
            return struct.pack('>HBB', len(data) + 4, kind, datatype) + data
        def gds(date):
            return (record(0, 2, struct.pack('>h', 600)) + record(1, 2, date) + record(2, 6, b'LB') +
                    record(5, 2, date) + record(6, 6, b'TOP\0') + record(7, 0) + record(4, 0))
        with tempfile.TemporaryDirectory() as folder:
            a, b = Path(folder) / 'a.gds', Path(folder) / 'b.gds'
            a.write_bytes(gds(b'\x00\x01' * 12))
            b.write_bytes(gds(b'\x00\x02' * 12))
            self.assertEqual(passive_top.gds_canonical_sha256(a), passive_top.gds_canonical_sha256(b))
            b.write_bytes(gds(b'\x00\x02' * 12).replace(b'TOP\0', b'TOQ\0'))
            self.assertNotEqual(passive_top.gds_canonical_sha256(a), passive_top.gds_canonical_sha256(b))


class ReviewBInterfaceRectTests(unittest.TestCase):
    def test_rects_become_figures(self):
        iface = interface()
        point = iface['active']['connection_points'][0]                     # TANK_P__B0 at TOP (85, -53)
        point['rects'] = [[[80.0, -55.0], [90.0, -51.0]], [[80.0, -65.0], [90.0, -61.0]]]
        rows = interface_v1.read_connection_points(iface)['IND_TANK']['L1']
        self.assertEqual([r['bbox_top'] for r in rows if r['name'] == 'TANK_P__B0'],
                         [[[-20.0, -105.0], [-10.0, -101.0]], [[-20.0, -115.0], [-10.0, -111.0]]])


class LayoutGen190Tests(unittest.TestCase):
    """Layout generator 1.9.0: pgs_ground.pins (G42) and vdd_ring segments / openings."""
    def iface(self):
        iface = PgsRiserTests().iface()
        def top(x, y):
            return [float(x + 100), float(y + 50)]
        iface['top_assembly']['pgs_ground'] = {
            'pin': 'PGS_GND', 'pin_layer': 'M2', 'pin_length_um': 2.0, 'pins': [[top(-0.5, 372.0), top(0.5, 374.0)]],
            'top_route': [{'layer': 'M2', 'bbox': [top(-0.5, 372.0), top(0.5, 380.0)]}],
            'stack': [{'layer': 'M2', 'bbox': [top(-4.5, 374.5), top(4.5, 380.0)]}]}
        return iface

    def test_pgs_ground_pins(self):
        asm = interface_v1.assembly_from_interface(self.iface())
        riser = asm['instances'][0]['pgs_riser']
        self.assertEqual(riser['to'], [0.0, 374.0])
        self.assertEqual(riser['width'], 9.0)
        asm['instances'] = asm['instances'][:1]
        out = flux_api.generate_assembly(asm, TECH)
        self.assertTrue(out['ok'], out['errors'])
        pgs = [p for p in out['pins'] if p['name'] == 'PGS_GND']
        self.assertEqual([(p['layer'], p['bbox']) for p in pgs], [('M2', [[-0.5, 372.0], [0.5, 374.0]])])

    def test_vdd_ring_segments(self):
        iface = self.iface()
        def top(x, y):
            return [float(x + 100), float(y + 50)]
        iface['top_assembly']['vdd_ring'] = {
            'layer': 'M9', 'layers': ['M9'], 'width': 10.0, 'outer': [top(-133, -280), top(133, 394)], 'pin': 'VDD_RING',
            'net': 'VDD', 'segments': [[top(-133, 384), top(133, 394)], [top(-133, -280), top(-123, 394)], [top(123, -280), top(133, 394)],
                                       [top(-133, -280), top(-30, -270)], [top(30, -280), top(133, -270)]],
            'openings': [{'bbox': [top(-30, -280), top(30, -270)]}], 'connectivity': {'connected': True}}
        rings = interface_v1.rings(iface)
        self.assertEqual(len(rings[1]['segments']), 5)
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertTrue(out['ok'], out['errors'])
        vdd = [p for p in out['ring_geometry']['polygons'] if p['ring_role'] == 'vdd_ac_ground']
        self.assertEqual(len(vdd), 5)
        self.assertEqual(out['rings'][1]['segments'][3], [[-133.0, -280.0], [-30.0, -270.0]])


class ReviewCPgsTests(unittest.TestCase):
    """PGS_GND meets the TOP declaration for every magnet, or the assembly fails."""
    def iface(self, pins):
        iface = LayoutGen190Tests().iface()
        iface['passive']['magnets'][1]['design'] = dict(TAIL, parameters=dict(TAIL['parameters'], pgs_enabled=True, pgs_extent=30))
        def top(x, y):
            return [float(x + 100), float(y + 50)]
        iface['top_assembly']['pgs_ground']['pins'] = [[top(*a), top(*b)] for a, b in pins]
        iface['top_assembly']['pgs_ground']['stack'] = []
        return iface

    def test_two_magnets_and_an_off_axis_pin(self):
        # Tank pin off its axis below it (x 60), tail pin above the tail (MX: it opens upwards).
        iface = self.iface([((59.5, -200.0), (60.5, -198.0)), ((-0.5, 364.0), (0.5, 366.0))])
        asm = interface_v1.assembly_from_interface(iface)
        out = flux_api.generate_assembly(asm, TECH)
        self.assertTrue(out['ok'], out['errors'])
        pgs = sorted(p['bbox'] for p in out['pins'] if p['name'] == 'PGS_GND')
        self.assertEqual(pgs, [[[-0.5, 364.0], [0.5, 366.0]], [[59.5, -200.0], [60.5, -198.0]]])
        tank = out['instances'][0]['pgs_riser']
        # Along the axis out of the coil first, then across (contract 15(b)).
        self.assertEqual(tank['route'], [[0.0, 0.0], [0.0, -85.0], [60.0, -85.0], [60.0, -200.0]])

    def test_declaration_without_a_pgs_fails(self):
        iface = self.iface([((14.5, 372.0), (15.5, 374.0))])
        iface['passive']['magnets'][0]['design'] = dict(TANK)          # no PGS on the tank
        iface['passive']['magnets'][1]['design'] = dict(TAIL)
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertFalse(out['ok'])
        self.assertIn('assembly_pgs_pin_mismatch', [e['code'] for e in out['errors']])


class ReviewCRingTests(unittest.TestCase):
    """ring openings from segments / openings[].cut (layout generator 1.9.0), not gaps."""
    def test_openings_cut(self):
        iface = interface()
        def top(x, y):
            return [float(x + 100), float(y + 50)]
        # A VDD ring that the tank legs (x -20..-10 / 10..20, down to -163) cross at y -150.
        iface['top_assembly']['vdd_ring'] = {'layer': 'M9', 'width': 10.0, 'outer': [top(-133, -150), top(133, 394)],
                                             'pin': 'VDD_RING', 'net': 'VDD', 'encloses': False}
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertIn('assembly_ring_leg_cross', [e['code'] for e in out['errors']])
        iface['top_assembly']['vdd_ring']['openings'] = [
            {'side': 'ring_bottom', 'cut': [top(-24, -150), top(-6, -140)]}, {'side': 'ring_bottom', 'cut': [top(6, -150), top(24, -140)]}]
        self.assertEqual(len(interface_v1.rings(iface)[1]['gaps']), 2)
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertNotIn('assembly_ring_leg_cross', [e['code'] for e in out['errors']])


class ReviewCWriteBackTests(unittest.TestCase):
    """a write-back never refreshes an EM result's ring hash; a ring change stays stale downstream."""
    def test_ring_change_stays_stale(self):
        iface = interface()
        def top(x, y):
            return [float(x + 100), float(y + 50)]
        iface['top_assembly']['gnd_ring'] = {'outer': [top(-133, -280), top(133, 394)], 'width': 20.0, 'layer': 'AP'}
        iface['top_assembly']['vdd_ring'] = {'outer': [top(-133, -280), top(133, 394)], 'width': 10.0, 'layer': 'M9'}
        iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(iface)      # as the layout generator writes it
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        nport = fake_nport(out)
        written = interface_v1.write_passive(iface, out, nport)
        changed = copy.deepcopy(written)
        changed['top_assembly']['vdd_ring']['outer'][0][0] -= 5.0
        changed['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(changed)
        self.assertEqual(interface_v1.em_status(changed), 'stale')
        with self.assertRaises(ValueError):                      # old result + old nport on the new rings
            interface_v1.write_passive(changed, out, nport)
        rewritten = interface_v1.write_passive(changed, out)     # passive section only: the stored EM result is invalidated
        self.assertEqual(rewritten['passive']['em']['ring_hash'], 'invalidated')          #
        self.assertEqual(rewritten['passive']['em']['invalidated']['former_ring_hash'], written['passive']['em']['ring_hash'])
        self.assertEqual(interface_v1.em_status(rewritten), 'stale')
        hier = ds_compat.shared_hier()
        self.assertEqual(hier_call(hier.em_status, written), 'current')
        changed['top_assembly']['ring_hash'] = hier.section_hash({'gnd_ring': changed['top_assembly']['gnd_ring'],
                                                                   'vdd_ring': changed['top_assembly']['vdd_ring']})
        self.assertEqual(hier_call(hier.em_status, changed), 'stale')
        rewritten['top_assembly']['ring_hash'] = changed['top_assembly']['ring_hash']
        self.assertEqual(hier_call(hier.em_status, rewritten), 'stale')


class ReviewDTests(unittest.TestCase):
    """."""
    def test_keepout_on_the_pgs_pin_is_reported(self):
        iface = LayoutGen190Tests().iface()
        asm = interface_v1.assembly_from_interface(iface)
        asm['instances'] = asm['instances'][:1]
        # An Active M2 structure exactly on the declared PGS_GND box: no landing exemption for it.
        asm['constraints'] = dict(asm['constraints'], keepouts=[{'layer': 'M2', 'bbox': [[-0.5, 372.0], [0.5, 374.0]], 'name': 'X'}])
        out = flux_api.generate_assembly(asm, TECH)
        self.assertIn('assembly_keepout', [e['code'] for e in out['errors']])
        asm['constraints']['keepouts'] = [{'layer': 'M2', 'bbox': [[-0.5, 200.0], [0.5, 202.0]], 'name': 'Y'}]   # mid lead
        out = flux_api.generate_assembly(asm, TECH)
        self.assertIn('assembly_keepout', [e['code'] for e in out['errors']])

    def test_ring_openings_formats(self):
        base = interface()
        def top(x, y):
            return [float(x + 100), float(y + 50)]
        ring = {'layer': 'M9', 'width': 10.0, 'outer': [top(-133, -150), top(133, 394)], 'pin': 'VDD_RING', 'net': 'VDD',
                'encloses': False}
        cut = [[top(-24, -150)[0], top(-24, -150)[1], top(-6, -140)[0], top(-6, -140)[1]],
               [top(6, -150)[0], top(6, -150)[1], top(24, -140)[0], top(24, -140)[1]]]
        segments = [[top(-133, 384), top(133, 394)], [top(-133, -150), top(-123, 394)], [top(123, -150), top(133, 394)],
                    [top(-133, -150), top(-24, -140)], [top(-6, -150), top(6, -140)], [top(24, -150), top(133, -140)]]
        flat = [[a[0], a[1], b[0], b[1]] for a, b in segments]
        for case in ('cut', 'segments', 'flat_segments', 'both'):
            iface = copy.deepcopy(base)
            record = dict(ring)
            if case in ('cut', 'both'):
                record['openings'] = [{'side': [0, 0, 1, 1], 'cut': c, 'width_um': 18.0} for c in cut]
            if case in ('segments', 'both'):
                record['segments'] = segments
            if case == 'flat_segments':
                record['segments'] = flat
            iface['top_assembly']['vdd_ring'] = record
            out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
            self.assertNotIn('assembly_ring_leg_cross', [e['code'] for e in out['errors']], case)
            self.assertNotIn('assembly_failed', [e['code'] for e in out['errors']], case)


class ReviewDStaleTests(unittest.TestCase):
    """any interface change that shapes the EM geometry makes the stored nport stale."""
    def setUp(self):
        iface = LayoutGen190Tests().iface()
        iface['passive']['magnets'] = iface['passive']['magnets'][:1]
        iface['active']['connection_points'] = [p for p in iface['active']['connection_points'] if p['magnet'] == 'IND_TANK']
        iface['top_assembly']['vdd_ring'] = {'outer': iface['top_assembly']['gnd_ring']['outer'], 'width': 10.0, 'layer': 'M9'}
        iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(iface)
        self.iface = iface
        self.out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertTrue(self.out['ok'], self.out['errors'])
        self.nport = fake_nport(self.out)
        self.written = interface_v1.write_passive(iface, self.out, self.nport)
        self.assertEqual(interface_v1.em_status(self.written), 'current')

    def changes(self):
        def point(d):
            d['active']['connection_points'][0]['at'][1] -= 4.0
        def legs(d):
            d['active']['legs'] = [{'magnet': 'IND_TANK', 'leg': 'L1', 'min_width_um': 12.0}]
        def keepouts(d):
            # inside the EM projection (Passive_TOP at (100, 50); outside it a keep-out is no EM dependency)
            d['active']['keepouts'] = [{'layer': 'M9', 'bbox': [[100.0, 40.0], [102.0, 42.0]], 'name': 'K'}]
        def pgs(d):
            for box in d['top_assembly']['pgs_ground']['pins']:
                box[0][0] += 5.0
                box[1][0] += 5.0
        def ring(d):
            d['top_assembly']['vdd_ring']['outer'][0][0] -= 5.0
        return dict(point=point, legs=legs, keepouts=keepouts, pgs_ground=pgs, ring=ring)

    def test_every_change_is_stale_and_refused(self):
        for name, change in self.changes().items():
            with self.subTest(change=name):
                changed = copy.deepcopy(self.written)
                change(changed)
                changed['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(changed)
                self.assertEqual(interface_v1.em_status(changed), 'stale')
                with self.assertRaises(ValueError):          # the old assembly + old nport on the changed file
                    interface_v1.write_passive(changed, self.out, self.nport)
                try:                                             # a result of another file is refused, or stays stale
                    rewritten = interface_v1.write_passive(changed, self.out)
                except ValueError:
                    continue
                self.assertEqual(interface_v1.em_status(rewritten), 'stale')

    def test_downstream(self):
        """Design tool api 1.10.1: hier.em_status compares em.interface_sections with the present sections, so every
        change is stale downstream too, before Flux re-assembles."""
        hier = ds_compat.shared_hier()
        self.assertEqual(hier_call(hier.em_status, self.written), 'current')
        self.assertEqual(self.written['passive']['em']['interface_sections'],
                         {key: hier.section_hash(self.written[key]) for key in ('active', 'top_assembly')})
        # api >= 1.14 (contract §18): a record with em_dep_hash names 'em_dep' instead of the whole sections
        if self.written['passive']['em'].get('em_dep_hash') and 'em_dep' in (hier.em_stale_sections.__doc__ or ''):
            expect = dict(point=['em_dep'], legs=['em_dep'], keepouts=['em_dep'], pgs_ground=['em_dep'], ring=['em_dep', 'ring'])
        else:
            expect = dict(point=['active'], legs=['active'], keepouts=['active'], pgs_ground=['top_assembly'], ring=['ring', 'top_assembly'])
        for name, change in self.changes().items():
            with self.subTest(change=name):
                changed = copy.deepcopy(self.written)
                change(changed)
                changed['top_assembly']['ring_hash'] = hier.section_hash({'gnd_ring': changed['top_assembly']['gnd_ring'],
                                                                           'vdd_ring': changed['top_assembly']['vdd_ring']})
                for key in ('active', 'top_assembly'):
                    changed[key]['hash'] = hier.section_hash(changed[key])
                self.assertEqual(hier_call(hier.em_status, changed), 'stale')
                self.assertEqual(sorted(hier_call(hier.em_stale_sections, changed)), sorted(expect[name]))
                # A write-back (no nport) never refreshes interface_sections.
                try:
                    rewritten = interface_v1.write_passive(changed, self.out)
                except ValueError:
                    continue
                self.assertEqual(rewritten['passive']['em']['interface_sections'],
                                 self.written['passive']['em']['interface_sections'])
                self.assertEqual(hier_call(hier.em_status, rewritten), 'stale')


class PolylineLegWidthTests(unittest.TestCase):
    """G36: a polyline leg is as wide as the Active landings on it (across the segment), at least min_width."""
    def test_width_from_landings(self):
        iface = interface()
        iface['active']['legs'] = [{'magnet': 'IND_TAIL', 'leg': 'L2', 'min_width_um': 3.96,
                                    'path_um': [[91.0, 346.0], [91.0, 355.0], [70.0, 355.0], [70.0, 395.0], [120.0, 395.0]]}]
        iface['active']['connection_points'].append(
            {'name': 'SN__X', 'net': 'SN', 'layer': 'M9', 'at': [100.0, 395.0], 'bbox': [[95.0, 392.0], [105.0, 398.0]],
             'magnet': 'IND_TAIL', 'leg': 'L2'})
        self.assertEqual(interface_v1.leg_overrides(iface, 'IND_TAIL')['L2']['width'], 6.0)   # height on a horizontal run
        iface['active']['connection_points'][-1]['bbox'] = [[69.0, 380.0], [71.0, 382.0]]       # on the vertical run
        iface['active']['legs'][0]['min_width_um'] = 5.0
        self.assertEqual(interface_v1.leg_overrides(iface, 'IND_TAIL')['L2']['width'], 5.0)   # never below min_width

    def test_a_wide_landing_belongs_to_the_nearest_segment(self):
        # The landing sits on the last, horizontal run.  Its long side also reaches past the distance to the vertical run,
        # which comes first in the path: taken across that one, the leg would be about seven times too wide.
        iface = interface()
        iface['active']['legs'] = [{'magnet': 'IND_TAIL', 'leg': 'L2', 'min_width_um': 3.96,
                                    'path_um': [[-24.5, -332.0], [-24.5, -324.0], [-35.95, -324.0], [-35.95, -232.5], [8.6, -232.5]]}]
        iface['active']['connection_points'] = [
            {'name': 'SN__AUX', 'net': 'SN', 'layer': 'M9', 'at': [-24.5, -232.5], 'bbox': [[-25.0, -233.0], [-24.0, -232.0]],
             'contact_rects': [[[-30.45, -235.0], [-18.55, -230.0]]], 'magnet': 'IND_TAIL', 'leg': 'L2'}]
        self.assertEqual(interface_v1.leg_overrides(iface, 'IND_TAIL')['L2']['width'], 5.0)



class ReviewEInterfaceTests(unittest.TestCase):
    """write-backs without a solve invalidate the EM record; constraints are inputs."""
    def setUp(self):
        base = ReviewDStaleTests()
        base.setUp()
        self.iface, self.out, self.nport, self.written = base.iface, base.out, base.nport, base.written

    def test_pgs_move_without_nport_invalidates(self):
        changed = copy.deepcopy(self.written)
        for box in changed['top_assembly']['pgs_ground']['pins']:
            box[0][0] += 5.0
            box[1][0] += 5.0
        new = flux_api.generate_assembly(interface_v1.assembly_from_interface(changed), TECH)
        self.assertTrue(new['ok'], new['errors'])
        rewritten = interface_v1.write_passive(changed, new)
        em = rewritten['passive']['em']
        self.assertEqual(em['assembly_hash'], 'invalidated')
        self.assertIn('reason', em['invalidated'])
        self.assertEqual(interface_v1.em_status(rewritten), 'stale')
        hier = ds_compat.shared_hier()
        self.assertNotEqual(hier_call(hier.em_status, rewritten), 'current')

    def test_constraints_are_inputs(self):
        changed = copy.deepcopy(self.written)
        changed['active']['legs'] = [{'magnet': 'IND_TANK', 'leg': 'L1', 'min_length_um': 50.0}]
        changed['active']['hash'] = 'new'
        self.assertEqual(interface_v1.em_status(changed), 'stale')
        with self.assertRaises(ValueError):
            interface_v1.write_passive(changed, self.out, self.nport)
        # interface_sections come from the solve (the nport), never from a later write-back.
        self.assertEqual(self.written['passive']['em']['interface_sections'], self.out['interface_sections'])


class ReviewEWidthTests(unittest.TestCase):
    def test_45_degree_landing_width(self):
        iface = interface()
        iface['active']['legs'] = [{'magnet': 'IND_TAIL', 'leg': 'L2', 'min_width_um': 2.0,
                                    'path_um': [[91.0, 346.0], [91.0, 355.0], [111.0, 375.0], [111.0, 395.0]]}]
        iface['active']['connection_points'].append(
            {'name': 'SN__X', 'net': 'SN', 'layer': 'M9', 'at': [101.0, 365.0], 'bbox': [[99.0, 363.0], [103.0, 367.0]],
             'magnet': 'IND_TAIL', 'leg': 'L2'})
        width = interface_v1.leg_overrides(iface, 'IND_TAIL')['L2']['width']
        self.assertAlmostEqual(width, 4 * 2 ** 0.5, places=4)          # 5.657 um across the 45-degree run
