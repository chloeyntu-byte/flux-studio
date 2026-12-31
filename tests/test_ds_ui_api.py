"""External UI API (VCO Design Studio): version, sketch, form metadata / rules, semantics, import as a package."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import flux_api
import flux_form
import geometry
import passive_registry
import structures

HH = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_d.json').read_text())
MODELS = ('coplanar_transformer', 'stacked_transformer', 'differential_inductor', 'octagonal_inductor')
COMBINATION_CODES = set(structures.REASONS)


def _check_combination_code(design):
    out = flux_api.check(design)
    codes = [e['code'] for e in out['errors']]
    return out, [code for code in codes if code in COMBINATION_CODES]


class VersionTests(unittest.TestCase):
    def test_version_fields_and_catalog_hash(self):
        v = flux_api.version()
        self.assertEqual(v['schema'], 'flux.version.v1')
        if (ROOT / '.git').exists():
            self.assertRegex(v['commit'] or '', r'^[0-9a-f]{40}$')
            self.assertIn(v['dirty'], (True, False))
            self.assertEqual(v['source'], 'git')
        else:                       # portable package: the VERSION file written by build_portable.py
            self.assertIn(v['source'], ('VERSION', 'unknown'))
        self.assertEqual(v['catalog_schema'], flux_api.CATALOG_SCHEMA)
        self.assertIsInstance(v['em_dep_version'], int)
        cat = flux_api.catalog()
        self.assertEqual(cat['version']['catalog_sha256'], v['catalog_sha256'])
        self.assertEqual(flux_api.catalog_sha256(cat), v['catalog_sha256'])
        body = {k: val for k, val in cat.items() if k != 'version'}
        import hashlib
        text = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.assertEqual(hashlib.sha256(text.encode('utf-8')).hexdigest(), v['catalog_sha256'])
        # the hash follows the catalog content
        changed = copy.deepcopy(cat)
        changed['structures'][0]['parameters'][0]['label_zh'] += 'x'
        self.assertNotEqual(flux_api.catalog_sha256(changed), v['catalog_sha256'])

    def test_version_file_fallback_without_git(self):
        with tempfile.TemporaryDirectory(prefix='flux_ver_') as tmp:
            path = Path(tmp) / 'VERSION'
            path.write_text(json.dumps({'commit': 'a' * 40, 'dirty': False, 'release': '9.9.9'}))
            with mock.patch('flux_version.git_identity', return_value=None), \
                    mock.patch.object(flux_api, 'VERSION_FILE', path):
                v = flux_api.version()
            self.assertEqual((v['commit'], v['dirty'], v['source'], v['release']), ('a' * 40, False, 'VERSION', '9.9.9'))
            with mock.patch('flux_version.git_identity', return_value=None), \
                    mock.patch.object(flux_api, 'VERSION_FILE', Path(tmp) / 'missing'):
                v = flux_api.version()
            self.assertEqual((v['commit'], v['dirty'], v['source']), (None, None, 'unknown'))
            self.assertTrue(v['catalog_sha256'])

    def test_packager_writes_version_file(self):
        packager = ROOT / 'delivery_tools' / 'build_portable.py'
        if not packager.exists():
            self.assertTrue((ROOT / 'VERSION').is_file())      # inside a portable package
            return
        self.assertIn("'VERSION'", packager.read_text())
        spec = importlib.util.spec_from_file_location('flux_packager', str(packager))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        files = module.package_files(ROOT)
        for name in ('flux_form.py', 'flux_nominal_technology.json', 'tests/test_ds_ui_api.py'):
            self.assertIn(name, files)


class SketchTests(unittest.TestCase):
    def assert_drawing(self, out):
        self.assertTrue(out['ok'], out['errors'])
        self.assertTrue(out['shapes'])
        for layer, shapes in out['shapes'].items():
            for shape in shapes:
                self.assertGreaterEqual(len(shape['points']), 3)
                self.assertIn('part', shape)
        self.assertTrue(out['pins'])
        for pin in out['pins']:
            self.assertEqual(set(pin) >= {'name', 'layer', 'position', 'bbox'}, True)
        (x0, y0), (x1, y1) = out['bounds']
        self.assertLess(x0, x1)
        self.assertLess(y0, y1)

    def test_every_structure_default_sketches_nominal(self):
        for model in [entry['id'] for entry in flux_api.catalog()['structures']]:
            out = flux_api.sketch({'model': model})
            self.assert_drawing(out)
            self.assertIs(out['nominal'], True)
            self.assertEqual(out['grid'], flux_api._nominal_technology()['grid'])
            self.assertTrue(all(re.fullmatch(r'NM\d', layer) for layer in out['shapes']), out['shapes'].keys())
            self.assertTrue(set(out['layers'].values()) <= set(out['nominal_technology']['layer_stack']))

def _port_cases():
    """(model, parameters) covering every port layout and every turn parity that changes one."""
    cases = [('octagonal_inductor', dict(turns=t, inner_diameter=150)) for t in (1, 1.5, 2, 2.5, 3, 3.5, 4)]
    cases += [('differential_inductor', dict(turns=t, inner_diameter=150)) for t in (1, 2, 3, 4)]
    cop = 'coplanar_transformer'
    cases += [(cop, dict(primary_turns=n, secondary_turns=n, inner_diameter=200)) for n in (1, 2, 3, 4)]
    cases += [(cop, dict(leg_placement='same_side_paired', primary_turns=n, secondary_turns=n, inner_diameter=200))
              for n in (1, 2, 3)]
    cases += [(cop, dict(leg_placement='same_side_paired', crossing_style='direct', primary_turns=1,
                         secondary_turns=1))]
    cases += [(cop, dict(leg_placement='same_side_nested', primary_turns=a, secondary_turns=b, inner_diameter=200))
              for a, b in ((1, 2), (2, 1), (2, 3), (3, 2), (3, 4), (4, 3), (4, 5), (5, 4), (4, 1), (2, 4))]
    cases += [(cop, dict(primary_turns=a, secondary_turns=b, inner_diameter=200)) for a, b in ((2, 1), (3, 2), (1, 3))]
    cases += [(cop, dict(leg_placement='same_side_paired', primary_turns=2, secondary_turns=1, inner_diameter=200))]
    for outer in ('primary', 'secondary'):
        cases += [(cop, dict(leg_placement='same_side_nested', outer_winding=outer, primary_turns=n, secondary_turns=n,
                             inner_diameter=200)) for n in (1, 2, 3)]
        cases += [(cop, dict(winding_style='concentric', leg_placement=placement, outer_winding=outer, primary_turns=a,
                             secondary_turns=b, inner_diameter=200))
                  for placement in ('opposite', 'same_side_paired', 'same_side_nested') for a, b in ((1, 1), (2, 1), (3, 2))]
    cases += [(cop, dict(winding_style='legacy_spiral', primary_turns=a, secondary_turns=b, inner_diameter=200))
              for a, b in ((1, 1), (2, 3), (3, 2), (1, 3))]
    cases += [(cop, dict(winding_style='legacy_implicit', primary_turns=1, secondary_turns=1, crossing_style=c))
              for c in ('cross', 'direct')]
    for placement in ('opposite', 'same_side_paired', 'same_side_nested'):
        for outer in ('secondary', 'primary'):
            for a, b in ((1, 1), (2, 2), (3, 3), (2, 3), (3, 2)):
                cases.append(('stacked_transformer', dict(leg_placement=placement, nested_outer=outer,
                                                          primary_turns=a, secondary_turns=b, inner_diameter=200)))
    return cases


class FormMetadataTests(unittest.TestCase):
    def test_every_parameter_has_chinese_label_help_and_group(self):
        cat = flux_api.catalog()
        order = [g['id'] for g in cat['form_groups']]
        self.assertEqual(order, ['body', 'legs', 'tap', 'pgs', 'ring', 'advanced'])
        self.assertEqual([g['order'] for g in cat['form_groups']], sorted(g['order'] for g in cat['form_groups']))
        for entry in cat['structures']:
            for field in entry['parameters']:
                with self.subTest(model=entry['id'], field=field['name']):
                    self.assertTrue((field.get('label_zh') or '').strip())
                    self.assertTrue((field.get('help_zh') or '').strip())
                    self.assertRegex(field['label_zh'], r'[一-鿿]|PGS|GND')
                    self.assertIn(field['group'], order)
                    for key in ('enabled_when', 'requires', 'excludes'):
                        self.assertIn(key, field)
                    if field.get('options'):
                        if field['name'] in flux_form.OPTION_TEXT_ZH:
                            self.assertEqual(set(field['options_zh']), set(field['options']))
        groups = {f['name']: f['group'] for e in cat['structures'] for f in e['parameters']}
        for name, group in groups.items():
            if name.startswith('pgs_'):
                self.assertEqual(group, 'pgs')
            if name.startswith('ring_'):
                self.assertEqual(group, 'ring')

def _first(rules, values):
    for constraint in rules['constraints']:
        if flux_api.eval_rule(constraint['when'], values) and (
                'require' not in constraint or not flux_api.eval_rule(constraint['require'], values)):
            return constraint['code']
    return None


def _random_coplanar(rng):
    style = rng.choice(['symmetric_interwoven'] * 4 + ['legacy_spiral', 'legacy_implicit'])
    w = rng.choice([8, 8, 10])
    p = dict(winding_style=style, leg_placement=rng.choice(structures.LEG_PLACEMENTS),
             crossing_style=rng.choice(structures.CROSSING_STYLES),
             primary_turns=rng.randint(1, 6), secondary_turns=rng.randint(1, 6),
             primary_width=8, secondary_width=w,
             primary_terminal_gap=rng.choice([None, None, 20]), secondary_terminal_gap=rng.choice([None, None, 24]),
             primary_center_tap=rng.random() < 0.5, secondary_center_tap=rng.random() < 0.5,
             tap_side=rng.choice(['auto', 'leg_side', 'opposite_side']),
             tap_lead=rng.choice(['auto', 'routed', 'lateral', 'none']),
             pgs_enabled=rng.random() < 0.5, ring_enabled=rng.random() < 0.5,
             pgs_connect_ring=rng.random() < 0.5)
    if rng.random() < 0.5:     # near-allowed: equal / differ-by-one turns are the interesting cases
        n = rng.randint(1, 5)
        p.update(primary_turns=n, secondary_turns=rng.choice([n, n + 1, max(1, n - 1)]))
    return p


class EvalRuleTests(unittest.TestCase):
    def test_operators(self):
        v = {'a': 3, 'b': 2.0, 's': 'x', 't': True, 'n': None, 'e': ''}
        ev = flux_api.eval_rule
        self.assertTrue(ev(True, v))
        self.assertFalse(ev(False, v))
        self.assertTrue(ev({'all': []}, v))
        self.assertFalse(ev({'any': []}, v))
        self.assertTrue(ev({'param': 'a', 'gt': {'param': 'b'}}, v))
        self.assertTrue(ev({'param': 'b', 'eq': 2}, v))
        self.assertFalse(ev({'param': 't', 'eq': 1}, v))         # booleans are not numbers
        self.assertFalse(ev({'param': 't', 'gt': 0}, v))
        self.assertTrue(ev({'param': 'n', 'eq': None}, v))
        self.assertTrue(ev({'param': 'e', 'eq': None}, v))       # blank = null
        self.assertTrue(ev({'param': 'missing', 'eq': None}, v))
        self.assertTrue(ev({'param': 'z', 'eq': 5}, v, {'z': 5}))
        self.assertFalse(ev({'param': 'n', 'lt': 1}, v))
        self.assertTrue(ev({'param': 's', 'in': ['x', 'y']}, v))
        self.assertTrue(ev({'param': 's', 'not_in': ['y']}, v))
        self.assertTrue(ev({'term': {'abs': {'sub': [{'param': 'b'}, {'param': 'a'}]}}, 'eq': 1}, v))
        self.assertTrue(ev({'term': {'mod': [{'param': 'a'}, 2]}, 'eq': 1}, v))
        self.assertTrue(ev({'term': {'min': [{'param': 'a'}, {'param': 'b'}]}, 'eq': 2}, v))
        self.assertTrue(ev({'term': {'max': [{'param': 'a'}, 7]}, 'ge': 7}, v))
        self.assertTrue(ev({'term': {'sub': [{'param': 's'}, 1]}, 'eq': None}, v))   # non-number -> null
        self.assertTrue(ev({'not': {'param': 'a', 'ne': 3}}, v))

    def test_malformed_raises(self):
        for bad in ({'param': 'a'}, {'param': 'a', 'eq': 1, 'ne': 2}, {'foo': 1}, {'all': {}}, [1],
                    {'param': 'a', 'in': 3}, {'term': {'sub': [1]}, 'eq': 0}, {'term': {'bogus': 1}, 'eq': 0},
                    {'any': [True, {'oops': 1}]}):
            with self.assertRaises(ValueError, msg=bad):
                flux_api.eval_rule(bad, {'a': 1})

def _mutate(node):
    """Change every dict / list of a returned structure in place."""
    if isinstance(node, dict):
        for key in list(node):
            if isinstance(node[key], (dict, list)):
                _mutate(node[key])
            elif key in ('eq', 'ne', 'code', 'label_zh', 'default'):
                node[key] = 'MUTATED'
        node['__mutated__'] = True
    elif isinstance(node, list):
        for item in node:
            _mutate(item)
        node.append('MUTATED')


class ReviewTests(unittest.TestCase):
    """."""

    def test_sketch_input_errors_are_structured(self):
        for design in ({'model': 'octagonal_inductor', 'layers': 123},
                       {'model': 'octagonal_inductor', 'layers': {'body': 5}},
                       {'model': 'octagonal_inductor', 'parameters': 'x'}, None, 7):
            for technology in (None, HH):
                out = flux_api.sketch(design, technology=technology)
                self.assertFalse(out['ok'])
                self.assertIn(out['errors'][0]['code'], ('invalid_design', 'invalid_layer'))
                self.assertEqual(out['shapes'], {})
        out = flux_api.sketch({'model': 'octagonal_inductor'}, technology={'no': 'layers'})
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'invalid_technology')

FORBIDDEN = ('tkinter', '_tkinter', 'matplotlib', 'cadence', 'runtime_config', 'cell_lifecycle', 'app',
             'emx_adapter', 'emx_page', 'plugin_context', 'flux_doctor')

CHILD = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import flux_api
out = {}
out['version'] = flux_api.version()
out['catalog'] = len(flux_api.catalog()['structures'])
out['check'] = flux_api.check({'model': 'coplanar_transformer'})['ok']
s = flux_api.sketch({'model': 'coplanar_transformer'})
out['sketch'] = [s['ok'], s['nominal'], len(s['pins'])]
r = flux_api.sketch({'model': 'octagonal_inductor'}, technology=sys.argv[2])
out['sketch_real'] = [r['ok'], r['nominal']]
out['form'] = len(flux_api.form_rules('stacked_transformer')['fields'])
out['extent'] = flux_api.extent({'model': 'coplanar_transformer'})['ok']
out['compat'] = flux_api.compat()['reference']
out['layouts'] = len(flux_api.feasible_layouts({'class': 'inductor', 'legs': [
    {'port': 'P', 'side': 'bottom', 'order': -1}, {'port': 'N', 'side': 'bottom', 'order': 1}]})['layouts'])
out['registry'] = len(flux_api.passive_registry()['structures'])
out['modules'] = sorted(sys.modules)
print(json.dumps(out))
'''


class ExternalImportTests(unittest.TestCase):
    def test_name_patterns_match_cadence(self):
        import backend
        import cadence
        import technology
        self.assertEqual(technology.NAME.pattern, cadence.NAME.pattern)
        self.assertEqual(backend.ROOT, cadence.ROOT)


if __name__ == '__main__':
    unittest.main()
