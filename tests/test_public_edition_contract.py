"""Public-edition contract: no flux_api entry point raises ImportError for a module this edition does not ship,
and a structure registered by an API 2 structure pack works through catalog / generate / compat / registry."""
import copy
import inspect
import json
import os
from pathlib import Path
import tempfile
import textwrap
import unittest

import flux_api
from core_only import setUpModule  # noqa: F401,E402

ROOT = Path(__file__).resolve().parents[1]
TECH = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_a.json').read_text())
DESIGN = {'model': 'differential_inductor', 'parameters': {'turns': 2, 'width': 10, 'spacing': 4, 'inner_diameter': 110},
          'layers': {'body': 'M9', 'crossing': 'M8'}}
MAGNET = {'name': 'L_TANK', 'origin': [0, 0], 'orientation': 'R0', 'design': copy.deepcopy(DESIGN)}
IFACE = {'passive': {'magnets': [copy.deepcopy(MAGNET)]}}
ARGUMENTS = {
    'design': DESIGN, 'technology': TECH, 'snapshot': TECH, 'iface': IFACE, 'magnet': MAGNET, 'assembly': {},
    'structure': 'differential_inductor', 'new_structure': 'differential_inductor', 'structure_id': 'differential_inductor',
    'model': 'differential_inductor', 'cls': 'inductor', 'expr': {'param': 'turns', 'gt': 1}, 'values': {'turns': 2},
    'active': {'class': 'inductor', 'legs': []}, 'geometry': {'polygons': [], 'vias': []}, 'params': {'turns': 2},
    'body': {}, 'designs': None,
}
SKIP = {'tap_capability', 'passive_registry'}     # slow probes; covered with offsets=False below


def public_functions():
    return sorted(name for name, value in vars(flux_api).items()
                  if not name.startswith('_') and inspect.isfunction(value)
                  and getattr(inspect.unwrap(value), '__module__', '') == 'flux_api')


class NoImportErrorTests(unittest.TestCase):
    def test_every_public_function_answers_without_the_optional_modules(self):
        called = []
        for name in public_functions():
            if name in SKIP:
                continue
            function = getattr(flux_api, name)
            kwargs = {}
            for parameter in inspect.signature(function).parameters.values():
                if parameter.default is inspect.Parameter.empty and parameter.kind in (
                        parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY):
                    kwargs[parameter.name] = copy.deepcopy(ARGUMENTS.get(parameter.name))
            try:
                function(**kwargs)
            except ImportError as exc:                    # the contract: never an ImportError
                self.fail('%s raised %s: %s' % (name, type(exc).__name__, exc))
            except Exception:                             # bad dummy input may still be refused
                pass
            called.append(name)
        self.assertGreater(len(called), 20)
        flux_api.tap_capability(offsets=False)
        flux_api.passive_registry(offsets=False)

    def test_assemble_interface_is_unavailable_with_and_without_legs(self):
        for legs in (True, False):
            out = flux_api.passive_assemble_interface(copy.deepcopy(IFACE), TECH, legs=legs)
            self.assertFalse(out['ok'])
            self.assertEqual(out['status'], 'unavailable')
            self.assertEqual(out['errors'][0]['code'], 'module_unavailable')

    def test_entries_with_interface_inputs_are_unavailable_not_failed(self):
        out = flux_api.switch_structure(copy.deepcopy(MAGNET), 'differential_inductor', technology=TECH,
                                        iface=copy.deepcopy(IFACE))
        self.assertNotIn('No module named', json.dumps(out))
        if not out.get('ok'):
            self.assertEqual(out['errors'][0]['code'], 'module_unavailable')
        assembly = {'schema': 'flux.assembly.v1', 'cell': 'PASSIVE_DUT', 'em_dependency_source': {'magnet': 'IND_A'},
                    'instances': [{'name': 'IND_A', 'design': copy.deepcopy(DESIGN), 'origin': [0, 0],
                                   'orientation': 'R0'}]}
        out = flux_api.generate_assembly(assembly, TECH)
        self.assertNotIn('No module named', json.dumps(out))
        self.assertEqual(out.get('status'), 'unavailable', out.get('errors'))
        self.assertEqual(out['errors'][0]['code'], 'module_unavailable')

    def test_core_has_no_coplanar_tap_planner(self):
        import leg_gaps
        import structure_packs
        structure_packs.ensure_loaded()
        if any(p['models'] for p in structure_packs.report()):
            self.skipTest('structure packs loaded')
        coplanar = {'winding_style': 'symmetric_interwoven', 'leg_placement': 'opposite', 'primary_turns': 2,
                    'secondary_turns': 2, 'primary_center_tap': True, 'secondary_center_tap': True}
        for name in ('axis_layout', 'axis_tap_plan', 'paired_exit_sign', 'combination_issue'):
            self.assertFalse(hasattr(leg_gaps, name), name)        # installed only by the coplanar pack

    def test_tuning_and_quick_model_report_the_fitter_unavailable(self):
        self.assertEqual(flux_api.passive_tune(IFACE, 'L_TANK', TECH)['status'], 'fmp_unavailable')
        self.assertEqual(flux_api.quick_model(DESIGN)['status'], 'fmp_unavailable')
        entry = next(s for s in flux_api.passive_registry(offsets=False)['structures'] if s['id'] == 'differential_inductor')
        self.assertIsNone(entry['model_pack']['id'])
        self.assertEqual(entry['model_pack']['status'], 'fmp_unavailable')


PACK = textwrap.dedent('''
    """Synthetic API 2 structure pack: the differential inductor under another id."""
    import copy
    PACK_NAME = 'synthetic_pack'
    PACK_VERSION = '0.0.1'
    FLUX_PACK_API = 2
    MODEL = 'synthetic_inductor'


    def build(result, layers, technology, model):
        from passive_symmetric import generate_differential
        return generate_differential(result['parameters'], layers, technology)


    def register(flux):
        import passive_registry
        import structures
        definition = copy.deepcopy(next(d for d in structures.MODEL_DEFINITIONS if d['id'] == 'differential_inductor'))
        definition.update(id=MODEL, title='Synthetic inductor')
        registry = copy.deepcopy(passive_registry.STRUCTURE_DATA['differential_inductor'])
        flux.register_structure(definition, build, registry=registry)
''')


class Api2PackTests(unittest.TestCase):
    def setUp(self):
        import structure_packs
        self.packs = structure_packs
        self.tmp = tempfile.TemporaryDirectory(prefix='flux_api2_pack_')
        (Path(self.tmp.name) / 'synthetic_pack.py').write_text(PACK)
        self.saved = {key: os.environ.get(key) for key in ('FLUX_PACKS', 'FLUX_PACKS_DISABLE')}
        os.environ['FLUX_PACKS'] = str(Path(self.tmp.name) / 'synthetic_pack.py')
        os.environ.pop('FLUX_PACKS_DISABLE', None)
        self.pack_dir = structure_packs.PACK_DIR
        structure_packs.PACK_DIR = Path(self.tmp.name) / 'none'
        structure_packs.reset()
        structure_packs.ensure_loaded()

    def tearDown(self):
        self.packs.reset()
        self.packs.PACK_DIR = self.pack_dir
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_catalog_generate_compat_and_registry(self):
        self.assertEqual([p['error'] for p in self.packs.report()], [None], self.packs.report())
        self.assertIn('synthetic_inductor', [s['id'] for s in flux_api.catalog()['structures']])
        out = flux_api.generate(dict(DESIGN, model='synthetic_inductor'), TECH, include_geometry=False)
        self.assertTrue(out['ok'], out['errors'])
        compat = flux_api.compat()
        self.assertIn('synthetic_inductor', compat['structures'])
        self.assertIsNone(compat['structures']['synthetic_inductor']['since'])
        registry = flux_api.passive_registry(offsets=False)
        self.assertIn('synthetic_inductor', [s['id'] for s in registry['structures']])


if __name__ == '__main__':
    unittest.main()
