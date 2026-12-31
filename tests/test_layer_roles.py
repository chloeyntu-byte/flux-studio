"""layer_roles on a fictional roles file and the fictional stack (the real roles files: test_sitedata_layer_roles)."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import layer_roles

TECH = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_a.json').read_text())
ROLES = {'schema': layer_roles.ROLES_SCHEMA, 'pdk': 'demo', 'metal_count': {'value': 9},
         'layers': dict({'metal%d' % k: {'name': 'M%d' % k} for k in range(1, 10)}, pad={'name': 'AP'}),
         'functional': {'thick': {'flux_name': 'top_thick', 'role': 'top'},
                        'under': {'flux_name': 'crossing', 'role': 'top-1'},
                        'legs': {'flux_name': 'leg_layers', 'role': 'top'},
                        'below': {'flux_name': 'leg_keepout_below', 'role': ['metal1', 'top-1'], 'range': True,
                                  'exclude_uses': ['under']}},
         'em_dep_keepout_margin_um': {'value': {'top': 3.0, 'default': 1.0}}}


class RolesTests(unittest.TestCase):
    def test_resolve_and_technology(self):
        got = layer_roles.resolve(ROLES)
        self.assertEqual(got['uses']['top_thick'], 'M9')
        self.assertEqual(got['uses']['crossing'], 'M8')
        self.assertEqual(got['leg_keepout_below'], ['M%d' % k for k in range(1, 8)])
        self.assertEqual(got['em_dep_keepout_margin_um'], {'M9': 3.0, 'default': 1.0})
        self.assertEqual(layer_roles.keepout_margins(got, {}, 2.0), ({'M9': 3.0}, 1.0))
        tech = layer_roles.technology_with_roles(TECH, ROLES)
        self.assertEqual(layer_roles.technology_constraints(tech),
                         {'leg_layers': ['M9'], 'leg_shadow_layers': got['leg_keepout_below']})

    def test_without_a_block_the_former_values_stay(self):
        self.assertEqual(layer_roles.contract_constraints(None), {})
        self.assertEqual(layer_roles.keepout_margins(None, {'M1': 1.5}, 2.0), ({'M1': 1.5}, 2.0))
        self.assertEqual(layer_roles.ground_route(None), 'M2')

    def test_a_file_of_another_schema_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'roles.json'
            path.write_text(json.dumps(dict(ROLES, schema='other')))
            with self.assertRaises(layer_roles.LayerRolesError):
                layer_roles.load(path)


if __name__ == '__main__':
    unittest.main()
