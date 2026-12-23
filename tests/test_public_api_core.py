"""The headless API of the core alone: one built-in structure, no structure pack, no interface-file module.

Covers catalog / version / check / generate / sketch / form rules / passive registry / compat / extent and the
structured refusal of a structure whose pack is not loaded.  Only the fictional example technology is used.
"""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import flux_api
from pack_support import isolate_packs

TECH = json.loads((ROOT / 'examples' / 'generic_technology.json').read_text())
DESIGN = {'model': 'differential_inductor', 'parameters': {'turns': 2, 'width': 8, 'spacing': 4, 'inner_diameter': 120,
                                                           'center_tap': True, 'pgs_enabled': False,
                                                           'ring_enabled': False}}


@unittest.skipIf((ROOT / 'builtin_packs').is_dir(), 'for a tree without the built-in structure packs')
class PublicApiCoreTests(unittest.TestCase):
    def setUp(self):
        isolate_packs(self)

    def test_catalog_lists_the_built_in_structure_with_form_metadata_and_version(self):
        catalog = flux_api.catalog()
        self.assertEqual([entry['id'] for entry in catalog['structures']], ['differential_inductor'])
        entry = catalog['structures'][0]
        self.assertTrue(entry['parameters'])
        self.assertTrue(entry['combinations'][0]['allowed'])
        self.assertIn('catalog_sha256', catalog['version'])
        self.assertIsNone(catalog['version']['em_dep_version'])
        self.assertEqual(flux_api.version()['catalog_sha256'], catalog['version']['catalog_sha256'])

    def test_check_generate_and_pins_on_the_example_technology(self):
        self.assertTrue(flux_api.check(DESIGN)['ok'])
        out = flux_api.generate(DESIGN, TECH)
        self.assertTrue(out['ok'], out['errors'])
        names = {pin['name'] for pin in out['pins']}
        self.assertTrue({'L1', 'L2', 'CTAP'} <= names, names)

    def test_missing_structure_pack_is_a_structured_error(self):
        out = flux_api.check({'model': 'coplanar_transformer', 'parameters': {}})
        self.assertFalse(out['ok'])
        self.assertTrue(out['errors'])
        out = flux_api.generate({'model': 'stacked_transformer', 'parameters': {}}, TECH)
        self.assertFalse(out['ok'])

    def test_sketch_without_technology_uses_the_nominal_stack(self):
        out = flux_api.sketch(DESIGN)
        self.assertTrue(out.get('ok'), out.get('errors'))
        self.assertEqual(out['nominal_technology']['name'], 'flux_nominal')

    def test_form_rules_and_values(self):
        rules = flux_api.form_rules('differential_inductor')
        self.assertTrue(rules)
        values = flux_api.form_values('differential_inductor', {'turns': 3})
        self.assertTrue(values)

    def test_passive_registry_and_compat_with_one_structure(self):
        import passive_registry
        self.assertEqual(passive_registry.structures('inductor'), ['differential_inductor'])
        self.assertEqual(passive_registry.structures('transformer'), [])
        registry = flux_api.passive_registry()
        self.assertTrue(registry)
        compat = flux_api.compat()
        self.assertIsNone(compat['em_dep_version'])

    def test_extent(self):
        out = flux_api.extent(DESIGN, TECH)
        self.assertTrue(out)


if __name__ == '__main__':
    unittest.main()
