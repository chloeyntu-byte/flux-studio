"""Passive classes (contract section 27 draft): registry, standard ports, class space, structure switching, coil / leg
stages, interface compatibility and the em_dep v6 fingerprint of former interface files."""
import copy
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
import gds_stream
import interface_v1
import magconn
import passive_generic
import passive_registry as reg
import passive_top
from test_interface_v1 import interface, TECH, TANK, TAIL

# em_dep v6 of test_interface_v1.interface(), computed with Flux 855a678 (before section 27): bit for bit.
BASE_EM_DEP = '89a43443cee214357a38cba77f5f8dfd17a3f18dee4e4bc45b95d5ea48b8a4c5'
BASE_EM_DEP_ASSEMBLY = '90431b26d5fe5a1303b1c5719ead551fd00b8e0151546f2b769785cbe1385e05'
BASE_GEOMETRY = 'b52eb00c21c125d4742d7e455782ebcf4bd4c792e84703ee9584345ccce9bfc7'

# One generating example per registered port layout (layer set 0 of the structure).
RING_SEQUENCE = dict(primary_width=6, secondary_width=6, spacing=8, coupling_gap=8, inner_diameter=124, terminal_gap=20)
LAYOUT_EXAMPLES = {
    'differential_inductor': {'same_side': dict(turns=2)},
    'octagonal_inductor': {'same_side': dict(turns=2), 'opposite_sides': dict(turns=1.5)},
    'coplanar_transformer': {
        'opposite': dict(primary_turns=2, secondary_turns=2),
        'same_side_paired:cross': dict(primary_turns=2, secondary_turns=2, primary_width=8, secondary_width=8, spacing=3,
                                       coupling_gap=3, inner_diameter=100),
        'same_side_paired:direct': dict(primary_turns=1, secondary_turns=1, primary_width=8, secondary_width=8,
                                        coupling_gap=3, inner_diameter=100),
        'same_side_nested:secondary_outer': dict(primary_turns=1, secondary_turns=2, primary_width=6, secondary_width=6,
                                                 spacing=3, coupling_gap=3, inner_diameter=124, terminal_gap=36,
                                                 primary_terminal_gap=17),
        'same_side_nested:primary_outer': dict(primary_turns=2, secondary_turns=1, primary_width=6, secondary_width=6,
                                               spacing=3, coupling_gap=3, inner_diameter=124, terminal_gap=36,
                                               secondary_terminal_gap=17),
        # smaller turn count even: the legs leave at the top
        'same_side_nested:secondary_outer:top': dict(primary_turns=2, secondary_turns=3, primary_width=6,
                                                     secondary_width=6, spacing=3, coupling_gap=3, inner_diameter=124,
                                                     terminal_gap=36),
        'same_side_nested:primary_outer:top': dict(primary_turns=3, secondary_turns=2, primary_width=6,
                                                   secondary_width=6, spacing=3, coupling_gap=3, inner_diameter=124,
                                                   terminal_gap=36),
        # equal turns: outer_winding decides
        'same_side_nested:secondary_outer:equal': dict(RING_SEQUENCE, primary_turns=1, secondary_turns=1),
        'same_side_nested:primary_outer:equal': dict(RING_SEQUENCE, primary_turns=3, secondary_turns=3),
        'same_side_nested:secondary_outer:equal:top': dict(RING_SEQUENCE, primary_turns=2, secondary_turns=2),
        'same_side_nested:primary_outer:equal:top': dict(RING_SEQUENCE, primary_turns=2, secondary_turns=2),
        'concentric:opposite': dict(RING_SEQUENCE, primary_turns=2, secondary_turns=3),
        'concentric:same_side_paired': dict(RING_SEQUENCE, primary_turns=3, secondary_turns=1),
        'concentric:same_side_nested:secondary_outer': dict(RING_SEQUENCE, primary_turns=1, secondary_turns=2),
        'concentric:same_side_nested:primary_outer': dict(RING_SEQUENCE, primary_turns=2, secondary_turns=2)},
    'stacked_transformer': {
        'opposite': dict(primary_turns=2, secondary_turns=2, inner_diameter=144),
        'same_side_paired': dict(primary_turns=2, secondary_turns=2, inner_diameter=144, primary_terminal_gap=20,
                                 secondary_terminal_gap=20, leg_pair_gap=20),
        'same_side_nested:secondary_outer': dict(primary_turns=1, secondary_turns=2, inner_diameter=144),
        'same_side_nested:primary_outer': dict(primary_turns=2, secondary_turns=1, inner_diameter=144)},
}


def layered(structure, params, set_=None):
    layers = reg._layer_set(reg.STRUCTURE_DATA[structure]['layer_sets'][0], reg._stack(TECH), {})
    return {'model': structure, 'parameters': dict(params, **(set_ or {}), pgs_enabled=False, ring_enabled=False),
            'layers': layers}


class RegistryTests(unittest.TestCase):
    def test_catalog_lookup_is_cached_per_registered_models(self):
        import backend
        first = reg._catalog()
        self.assertIs(reg._catalog(), first)
        extra = dict(copy.deepcopy(backend.MODEL_DEFINITIONS[0]), id='cache_probe_model')
        backend.EXTRA_MODELS.append(extra)
        try:
            self.assertIsNot(reg._catalog(), first)
        finally:
            backend.EXTRA_MODELS.remove(extra)
        self.assertNotIn('cache_probe_model', {e['id'] for e in reg._catalog()['structures']})

    def test_standard_port_map(self):
        for structure in reg.structures('inductor'):
            self.assertEqual({k: v['pin'] for k, v in reg.port_table(structure).items()},
                             {'P': 'L1', 'N': 'L2', 'CT': 'CTAP'})
            self.assertEqual(reg.pin_port(structure, 'CTAP'), 'CT')
            self.assertEqual(reg.resolve_leg(structure, 'N'), 'L2')
            self.assertEqual(reg.resolve_leg(structure, 'L2'), 'L2')
        for structure in reg.structures('transformer'):
            table = reg.port_table(structure)
            self.assertEqual({k: v['pin'] for k, v in table.items()},
                             {p: p for p in ('P1', 'P2', 'S1', 'S2', 'PCT', 'SCT')})
            self.assertEqual(table['PCT']['switch'], 'primary_center_tap')
            self.assertTrue(table['SCT']['optional'])
            self.assertFalse(table['S1']['optional'])

    def test_orientation_compose(self):
        self.assertEqual(reg.compose('R180', 'MY'), 'MX')
        self.assertEqual(reg.compose('MX', 'MY'), 'R180')
        self.assertEqual(reg.compose('R0', 'MY'), 'MY')
        for outer in passive_top.ORIENTATIONS:
            for inner in reg.MOVES:
                name = reg.compose(outer, inner)
                p = [3.0, -7.0]
                o, i, n = (passive_top.Transform([0, 0], k) for k in (outer, inner, name))
                self.assertEqual(n.point(p), o.point(i.point(p)))

class SpaceTests(unittest.TestCase):
    def test_unknown_class(self):
        with self.assertRaises(ValueError):
            reg.space('capacitor')


def tank_magnet(**extra):
    iface = interface()
    magnet = copy.deepcopy(iface['passive']['magnets'][0])
    magnet.update(role='inductor', port_map={'L1': 'P', 'L2': 'N', 'CTAP': 'CT'},
                  targets={'L': 1.2, 'f0': 10e9, 'Q_min': 12}, design_l_nh={'inductor': 1.2}, **extra)
    return iface, magnet


class GenerateTests(unittest.TestCase):
    PARAMS = dict(turns=2, inner_diameter=120, width=10, spacing=3, terminal_gap=20, center_tap=True, leg_length=80)

    def test_coil_only(self):
        out = flux_api.passive_generate('inductor', 'differential_inductor', self.PARAMS,
                                        pgs={'enabled': False}, ring={'enabled': False}, technology=TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['stage'], 'coil')
        self.assertEqual(out['design']['parameters']['leg_length'], 5.0)
        self.assertEqual(set(out['ports']), {'P', 'N', 'CT'})
        self.assertEqual(out['ports']['P'][0]['name'], 'L1')
        self.assertFalse(out['design']['parameters']['pgs_enabled'])

    def test_gds_dry_run(self):
        out = flux_api.passive_generate('inductor', 'differential_inductor', self.PARAMS, technology=TECH,
                                        legs={'P': {'length': 40}, 'N': {'length': 40}},
                                        pgs={'enabled': False}, ring={'enabled': False})
        geometry = out['assembly']['geometry']
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'coil.gds'
            receipt = gds_stream.write(path, 'COIL', geometry, gds_stream.default_layer_map(TECH), pins=out['pins'])
            self.assertEqual(receipt['unmapped'], [])
            cells, tops = magconn.read_gds(path)
            self.assertIn('COIL', tops)
            texts = {t[2] for t in cells['COIL']['texts']}
            self.assertEqual(texts, {p['name'] for p in out['pins']})
            self.assertEqual(len(cells['COIL']['polys']), receipt['polygons'] + receipt['via_enclosures'] + receipt['pins'])


def legacy_interface():
    # A former interface carries no layer rules (they entered later and are hashed into em_dep when present).
    iface = interface()
    iface['active'].pop('layer_rules', None)
    iface.pop('layer_rules', None)
    return iface


class InterfaceCompatTests(unittest.TestCase):
    def test_design_params_mismatch_is_refused(self):
        iface = interface()
        magnet = iface['passive']['magnets'][0]
        magnet.update(reg.magnet_fields(magnet['design']))
        magnet['params']['turns'] = 3
        with self.assertRaises(ValueError):
            interface_v1.assembly_from_interface(iface)
        magnet = dict(iface['passive']['magnets'][1], **{'class': 'transformer', 'structure': 'octagonal_inductor'})
        with self.assertRaises(ValueError):
            reg.magnet_design(magnet)

    def test_standard_port_names_in_connection_points(self):
        iface = interface()
        std = copy.deepcopy(iface)
        names = {'L1': 'P', 'L2': 'N', 'CTAP': 'CT'}
        for point in std['active']['connection_points']:
            point['leg'] = names[point['leg']]
        for leg in std['active']['legs']:
            leg['leg'] = names[leg['leg']]
        a = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        b = flux_api.generate_assembly(interface_v1.assembly_from_interface(std), TECH)
        self.assertTrue(b['ok'], b['errors'])
        self.assertEqual(a['geometry_hash'], b['geometry_hash'])
        self.assertEqual([(p['name'], p['leg']) for p in a['pins']], [(p['name'], p['leg']) for p in b['pins']])

    def test_write_back_keeps_section27_fields_only_for_new_form(self):
        iface = interface()
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        old = interface_v1.passive_section(out, previous=iface['passive'])
        self.assertNotIn('structure', old['magnets'][0])
        new = copy.deepcopy(iface)
        new['passive']['magnets'][0].update(reg.magnet_fields(new['passive']['magnets'][0]['design']),
                                            targets={'L': 1.1}, ports=['P', 'N', 'CT'], port_map={'L1': 'P'})
        section = interface_v1.passive_section(out, previous=new['passive'])
        row = section['magnets'][0]
        self.assertEqual(row['structure'], 'differential_inductor')
        self.assertEqual(row['targets'], {'L': 1.1})
        self.assertEqual(row['port_map'], {'L1': 'P'})
        self.assertEqual(reg.magnet_design(row), row['design'])
        self.assertNotIn('structure', section['magnets'][1])

    def test_coil_and_leg_stages_from_interface(self):
        iface = interface()
        coil = passive_generic.assemble_interface(iface, TECH, legs=False)
        self.assertTrue(coil['ok'], coil['errors'])
        self.assertEqual(coil['stage'], 'coil')
        self.assertEqual(coil['ports']['IND_TANK'], {'P': ['IND_TANK__P'], 'N': ['IND_TANK__N'], 'CT': ['IND_TANK__CT']})
        full = passive_generic.assemble_interface(iface, TECH, legs=True, reroot='auto')
        self.assertTrue(full['ok'], full['errors'])
        self.assertEqual(full['reroot'], [])
        self.assertEqual(full['ports']['IND_TANK']['CT'], ['TAP__CT'])
        self.assertEqual(sorted(full['ports']['IND_TAIL']), ['N', 'P'])

    def test_leg_model_inputs(self):
        iface = interface()
        iface['active']['legs'] = [{'magnet': 'IND_TANK', 'leg': 'L1', 'x_span_um': [-20, -10], 'direction': 'down',
                                    'root_box': [[-20, -110], [-10, -105]], 'farthest_point_y_um': -200}]
        legs = passive_generic.leg_model_inputs(iface, 'IND_TANK')
        self.assertEqual(legs['P'], dict(leg='L1', length_um=95.0, width_um=10.0, direction='down', polyline=False,
                                         min_length_um=None))


if __name__ == '__main__':
    unittest.main()
