"""Structure rules are the same whichever entry point a fresh process uses first, and structures without
passive-registry data (the API 1 example pack) get structured answers from tap_capability and extent."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from core_only import setUpModule  # noqa: F401,E402

ROOT = Path(__file__).resolve().parents[1]
CASE = r'''
import json, sys
from pathlib import Path
root, order, presets, name = sys.argv[1:5]
sys.path.insert(0, root)
import backend, flux_api
backend.PRESETS = Path(presets)
if order == 'catalog-first':
    flux_api.catalog()
try:
    design = backend.load_preset(name)['design']
except ValueError as exc:
    print(json.dumps({'refused': str(exc)[:80]}))
    raise SystemExit(0)
tech = json.loads((Path(root) / 'examples' / 'generic_technology.json').read_text())
out = flux_api.generate(design, tech, include_geometry=False)
print(json.dumps(dict(parameters=design['parameters'], model=design['model'], ok=out['ok'],
                      errors=[e['code'] for e in out['errors']]), sort_keys=True))
'''


class ColdStartOrderTests(unittest.TestCase):
    def run_case(self, order, presets, name):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        proc = subprocess.run([sys.executable, '-B', '-c', CASE, str(ROOT), order, presets, name], cwd=presets,
                              env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_stored_presets_read_the_same_first_or_after_the_catalog(self):
        with tempfile.TemporaryDirectory(prefix='flux_presets_') as presets:
            cases = {'diff-old': dict(model='differential_inductor', parameters=dict(turns=3, width=8)),
                     'coplanar-1-3': dict(model='coplanar_transformer', parameters=dict(
                         primary_turns=1, secondary_turns=3, pgs_enabled=False, ring_enabled=False))}
            for name, design in cases.items():
                (Path(presets) / (name + '.json')).write_text(json.dumps(dict(schema='tfgen.design.v2', design=design)))
            for name in cases:
                first = self.run_case('preset-first', presets, name)
                after = self.run_case('catalog-first', presets, name)
                self.assertEqual(first, after, name)
            # with the coplanar pack installed, a stored 1:3 preset is a legacy spiral and draws
            coplanar = self.run_case('catalog-first', presets, 'coplanar-1-3')
            if 'refused' not in coplanar:
                self.assertEqual(coplanar['parameters']['winding_style'], 'legacy_spiral')
                self.assertTrue(coplanar['ok'], coplanar['errors'])


class RegistrylessStructureTests(unittest.TestCase):
    def setUp(self):
        import structure_packs
        self.packs = structure_packs
        self.saved = {key: os.environ.get(key) for key in ('FLUX_PACKS', 'FLUX_PACKS_DISABLE')}
        os.environ['FLUX_PACKS'] = str(ROOT / 'examples' / 'packs' / 'example_tapped_inductor.py')
        os.environ.pop('FLUX_PACKS_DISABLE', None)
        self.empty = tempfile.TemporaryDirectory(prefix='flux_no_packs_')
        self.pack_dir = structure_packs.PACK_DIR
        structure_packs.PACK_DIR = Path(self.empty.name)
        structure_packs.reset()
        structure_packs.ensure_loaded()

    def tearDown(self):
        self.packs.reset()
        self.packs.PACK_DIR = self.pack_dir
        self.empty.cleanup()
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_api1_example_pack_gets_structured_answers(self):
        import flux_api
        model = 'example_tapped_inductor'
        self.assertIn(model, [s['id'] for s in flux_api.catalog()['structures']])
        caps = flux_api.tap_capability(structures=[model], offsets=False)
        self.assertEqual(caps['structures'][model]['supported'], False)
        self.assertEqual(caps['structures'][model]['reason'], 'not_in_passive_registry')
        unknown = flux_api.tap_capability(structures=['no_such_structure'], offsets=False)
        self.assertEqual(unknown['structures']['no_such_structure']['reason'], 'unknown_structure')
        out = flux_api.extent({'model': model})
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'invalid_design')
        self.assertIn('passive-registry', out['errors'][0]['message'])


if __name__ == '__main__':
    unittest.main()
