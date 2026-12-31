"""Rule generalization: no built-in leg-layer default, explicit keepout.provisional, demoted layout-policy rules,
ds.flux_handoff.v1 geometry 'none'."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import ds_handoff
import flux_api
import interface_v1
import layer_roles
import passive_top
from test_interface_v1 import interface
from test_passive_top import BARE_TECH, TECH, assembly

KEEP = {'layer': 'M9', 'bbox': [[180, -70], [190, -60]], 'name': 'K'}


def bare_interface():
    iface = interface()
    iface['active'].pop('layer_rules')
    return iface


def codes(rows):
    return [row['code'] for row in rows]


class NoDefaultLegRulesTests(unittest.TestCase):
    def pgs_under_leg(self):
        data = assembly(constraints='contract')
        data['instances'][0]['design']['parameters'].update(pgs_enabled=True, pgs_extent=95)
        return data

    def test_bare_technology_does_not_apply_m9_to_a_foreign_leg_layer(self):
        data = assembly(constraints='contract')
        out = flux_api.generate_assembly(data, BARE_TECH)
        self.assertNotIn('assembly_leg_layer', codes(out['warnings']))
        out = flux_api.generate_assembly(dict(data, constraints={'leg_layers': ['M8']}), BARE_TECH)
        self.assertIn('assembly_leg_layer', codes(out['warnings']))      # an explicit constraint is still reported ...
        self.assertNotIn('assembly_leg_layer', codes(out['errors']))     # ... as a warning

    def test_technology_contract_roles_are_used(self):
        out = flux_api.generate_assembly(self.pgs_under_leg(), TECH)
        self.assertIn('assembly_leg_shadow', codes(out['errors']))
        self.assertNotIn('assembly_no_leg_layer_rules', codes(out['warnings']))
        self.assertEqual(out['constraints']['leg_layers'], ['M9'])
        self.assertEqual(layer_roles.technology_constraints(TECH)['leg_shadow_layers'][0], 'M1')
        self.assertEqual(layer_roles.technology_constraints(BARE_TECH), {})

    def test_interface_layer_rules_win_over_the_technology(self):
        iface = bare_interface()
        iface['layer_rules'] = {'uses': {'leg_layers': ['M8']}, 'leg_keepout_below': ['M1']}
        asm = interface_v1.assembly_from_interface(iface)
        self.assertEqual(asm['constraints']['leg_layers'], ['M8'])
        out = flux_api.generate_assembly(asm, TECH)
        self.assertEqual(out['constraints']['leg_layers'], ['M8'])
        self.assertEqual(out['constraints']['leg_shadow_layers'], ['M1'])

class ProvisionalTests(unittest.TestCase):
    def iface(self, owner, **keep):
        iface = interface()
        iface['passive']['owner'] = owner
        iface['active']['keepouts'] = [dict(KEEP, **keep)]
        return iface

    def test_explicit_field_is_read(self):
        asm = interface_v1.assembly_from_interface(self.iface('flux', provisional=True))
        self.assertTrue(asm['constraints']['keepouts'][0]['provisional'])
        self.assertNotIn('interface_warnings', asm)
        asm = interface_v1.assembly_from_interface(self.iface('layout-gen (temp)', provisional=False))
        self.assertFalse(asm['constraints']['keepouts'][0]['provisional'])     # explicit beats the owner inference
        self.assertNotIn('interface_warnings', asm)

    def test_no_field_and_no_layout_gen_owner_is_not_provisional(self):
        asm = interface_v1.assembly_from_interface(self.iface('flux'))
        self.assertNotIn('provisional', asm['constraints']['keepouts'][0])
        self.assertNotIn('interface_warnings', asm)

    def test_old_interface_is_inferred_once_with_a_warning(self):
        asm = interface_v1.assembly_from_interface(self.iface('layout-gen (temporary Passive_TOP)'))
        self.assertTrue(asm['constraints']['keepouts'][0]['provisional'])
        self.assertEqual(codes(asm['interface_warnings']), ['interface_provisional_inferred'])
        out = flux_api.generate_assembly(asm, TECH)
        self.assertIn('interface_provisional_inferred', codes(out['warnings']))
        self.assertEqual(codes(out['warnings']).count('interface_provisional_inferred'), 1)

    def test_warning_does_not_change_the_assembly_hash(self):
        old = interface_v1.assembly_from_interface(self.iface('layout-gen (t)'))
        new = interface_v1.assembly_from_interface(self.iface('layout-gen (t)', provisional=True))
        self.assertEqual(passive_top.assembly_inputs_hash(old), passive_top.assembly_inputs_hash(new))

    @staticmethod
    def combinations(iface):
        """The interface with both owners and every way to write the flag (absent, true, false)."""
        for owner in ('layout-gen (temporary Passive_TOP)', 'flux'):
            for flag in (None, True, False):
                out = copy.deepcopy(iface)
                out['passive']['owner'] = owner
                for item in out['active']['keepouts']:
                    item.pop('provisional', None)
                    if flag is not None:
                        item['provisional'] = flag
                yield (owner.split()[0], flag), out

class DemotedRulesTests(unittest.TestCase):
    def test_leg_layer_and_undeclared_area_are_warnings_the_physical_rules_stay_errors(self):
        data = assembly(constraints={'leg_layers': ['M8']})
        out = flux_api.generate_assembly(data, TECH)
        self.assertEqual(codes(out['errors']), [])
        self.assertIn('assembly_leg_layer', codes(out['warnings']))
        # shadow, keep-out overlap and leg width stay errors
        data = assembly(constraints='contract')
        data['instances'][0]['design']['parameters'].update(pgs_enabled=True, pgs_extent=95)
        self.assertIn('assembly_leg_shadow', codes(flux_api.generate_assembly(data, TECH)['errors']))
        keep = {'layer': 'M9', 'bbox': [[-20, -120], [-10, -110]], 'name': 'BRIDGE'}
        self.assertIn('assembly_keepout', codes(flux_api.generate_assembly(assembly(constraints={'keepouts': [keep]}), TECH)['errors']))
        rows = {'min_leg_width': [{'magnet': 'IND_TANK', 'leg': 'L1', 'min_width_um': 500.0}]}
        self.assertIn('assembly_min_leg_width', codes(flux_api.generate_assembly(assembly(constraints=rows), TECH)['errors']))


class HandoffGeometryTests(unittest.TestCase):
    def package(self, geometry):
        return {'schema': 'ds.flux_handoff.v1', 'design': {'model': 'differential_inductor', 'parameters': {}},
                'ds_handoff': {'id': 'h1', 'geometry': geometry}}

    def test_none_is_written_and_kept(self):
        _design, handoff = ds_handoff.unwrap(self.package('none'))
        self.assertEqual(handoff['geometry'], 'none')
        self.assertNotIn('geometry_legacy', handoff)
        self.assertTrue(ds_handoff.geometry_free({}, handoff, {}))

    def test_old_flux_value_is_read_and_written_as_none(self):
        _design, handoff = ds_handoff.unwrap(self.package('flux'))
        self.assertEqual((handoff['geometry'], handoff['geometry_legacy']), ('none', 'flux'))
        self.assertTrue(ds_handoff.geometry_free({}, {'geometry': 'flux'}, {}))
        self.assertTrue(ds_handoff.geometry_free({}, {'geometry': 'flux'}, {'width': {'type': 'float'}}))
        self.assertFalse(ds_handoff.geometry_free({'parameters': {'width': 5}}, {'geometry': 'full'}, {'width': {'type': 'float'}}))

    def test_normalize_does_not_touch_the_input(self):
        given = {'geometry': 'flux'}
        ds_handoff.normalize_geometry(given)
        self.assertEqual(given, {'geometry': 'flux'})


if __name__ == '__main__':
    unittest.main()
