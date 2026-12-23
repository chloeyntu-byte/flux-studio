"""External UI API: version, sketch, form metadata / rules, semantics, import as a package."""
import copy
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

GENERIC_A_PATH = ROOT / 'tests' / 'fixtures' / 'generic_a.json'
GENERIC_A = json.loads(GENERIC_A_PATH.read_text())
MODEL = 'differential_inductor'
MODELS = (MODEL,)
COMBINATION_CODES = set(structures.REASONS)


def _check_combination_code(design):
    out = flux_api.check(design)
    codes = [e['code'] for e in out['errors']]
    return out, [code for code in codes if code in COMBINATION_CODES]


def _pack_models():
    """Structure-pack models registered in this run (packs/ or FLUX_PACKS); the core alone has none."""
    import backend
    return {item['id'] for item in backend.models()} - {'differential_inductor'}


def _unloaded(models=('octagonal_inductor', 'coplanar_transformer', 'stacked_transformer')):
    return [model for model in models if model not in _pack_models()]


CORE_ONLY = 'structure packs are loaded: this check covers the core alone'


class VersionTests(unittest.TestCase):
    def test_version_fields_and_catalog_hash(self):
        v = flux_api.version()
        self.assertEqual(v['schema'], 'flux.version.v1')
        if (ROOT / '.git').exists():
            self.assertRegex(v['commit'] or '', r'^[0-9a-f]{40}$')
            self.assertIn(v['dirty'], (True, False))
            self.assertEqual(v['source'], 'git')
        else:                       # packaged copy: the VERSION file
            self.assertIn(v['source'], ('VERSION', 'unknown'))
        self.assertEqual(v['catalog_schema'], flux_api.CATALOG_SCHEMA)
        self.assertIsInstance(v['em_dep_version'], (int, type(None)))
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
            self.assertEqual(out['grid'], json.loads((ROOT / 'flux_nominal_technology.json').read_text())['grid'])
            self.assertTrue(all(re.fullmatch(r'NM\d', layer) for layer in out['shapes']), out['shapes'].keys())
            self.assertTrue(set(out['layers'].values()) <= set(out['nominal_technology']['layer_stack']))

    def test_every_allowed_combination_and_tap_sketches(self):
        cases = [(MODEL, {'center_tap': True}), (MODEL, {'turns': 1}), (MODEL, {'turns': 3}),
                 (MODEL, {'center_tap': True, 'tap_lead': 'lateral'}),
                 (MODEL, {'pgs_enabled': True, 'ring_enabled': True})]
        for model, params in cases:
            with self.subTest(model=model, params=params):
                self.assert_drawing(flux_api.sketch({'model': model, 'parameters': params}))

    def test_unsupported_structure_is_a_structured_error(self):
        # structures that live in a structure pack are not part of the core
        for model in _unloaded():
            out = flux_api.sketch({'model': model})
            self.assertFalse(out['ok'])
            self.assertEqual(out['shapes'], {})
            self.assertEqual(out['errors'][0]['code'], 'invalid_design')
            self.assertFalse(flux_api.check({'model': model})['ok'])

    def test_technology_and_layers(self):
        out = flux_api.sketch({'model': MODEL, 'layers': {'body': 'M6'}, 'parameters': {'ring_enabled': False}},
                              technology=GENERIC_A)
        self.assert_drawing(out)
        self.assertIs(out['nominal'], False)
        self.assertEqual(out['layers']['body'], 'M6')
        self.assertIn('M6', out['shapes'])
        self.assertEqual(out['layer_stack'][0], 'M1')
        self.assertEqual(out['layer_stack'][-1], 'AP')
        nominal = flux_api.sketch({'model': MODEL, 'layers': {'body': 'M6'}})
        self.assertTrue(nominal['ok'])
        self.assertIn('nominal_layers_ignored', [w['code'] for w in nominal['warnings']])
        # the nominal stack uses the same rules under other layer names: same geometry
        real = flux_api.sketch({'model': MODEL}, technology=GENERIC_A)
        nom = flux_api.sketch({'model': MODEL})
        self.assertEqual(real['bounds'], nom['bounds'])
        self.assertEqual([p['position'] for p in real['pins']], [p['position'] for p in nom['pins']])

    def test_errors_are_returned(self):
        out = flux_api.sketch({'model': MODEL, 'parameters': {'width': -1}})
        self.assertFalse(out['ok'])
        self.assertIn('parameter_range', [e['code'] for e in out['errors']])
        out = flux_api.sketch('not a design')
        self.assertFalse(out['ok'])
        self.assertTrue(out['errors'])


def _port_cases():
    """(model, parameters) covering every turn parity that can change the port layout."""
    return [(MODEL, dict(turns=t, inner_diameter=150)) for t in (1, 2, 3, 4, 5)]


class SemanticsTests(unittest.TestCase):
    def test_catalog_semantics_present(self):
        cat = flux_api.catalog()
        sem = cat['semantics']
        for key in ('coordinates', 'leg_direction', 'tap_lead', 'shielding', 'inconsistencies'):
            self.assertIn(key, sem)
        if 'coplanar_transformer' in _pack_models():       # two-winding placement semantics come with the pack
            for item in ('opposite', 'same_side_paired', 'same_side_nested'):
                self.assertIn(item, sem['placement'])
        elif not _pack_models():
            self.assertNotIn('placement', sem)
        for entry in cat['structures']:
            self.assertTrue(entry['semantics']['exceptions'])
            self.assertTrue(entry['semantics']['port_layouts'])

    def test_port_layouts_match_drawn_pins(self):
        """semantics port_layouts (R0): for every turn parity exactly one layout's ``when`` holds, and its side,
        x side and outward rank match every drawn main pin."""
        if _pack_models():
            self.skipTest(CORE_ONLY)
        registry = {item['id']: item for item in flux_api.passive_registry()['structures']}
        layouts = {e['id']: e['semantics']['port_layouts'] for e in flux_api.catalog()['structures']}
        used = set()
        for model, params in _port_cases():
            with self.subTest(model=model, params=params):
                pin_of = {std: spec['pin'] for std, spec in registry[model]['ports'].items()}
                values = flux_api.form_values(model, params)
                hits = [l for l in layouts[model] if flux_api.eval_rule(l['when'], values)]
                self.assertEqual(len(hits), 1, [l['id'] for l in hits])
                layout = hits[0]
                used.add((model, layout['id']))
                out = flux_api.sketch({'model': model, 'parameters': dict(params, pgs_enabled=False,
                                                                          ring_enabled=False)})
                self.assertTrue(out['ok'], out['errors'])
                (x0, y0), (x1, y1) = out['bounds']
                self.assertTrue(x0 < 0 < x1 and y0 < 0 < y1)         # origin = coil centre
                pins = {p['name']: p for p in out['pins']}
                for std, (side, order) in layout['ports'].items():
                    x, y = pins[pin_of[std]]['position']
                    self.assertEqual(side, 'top' if y > 0 else 'bottom', (layout['id'], std, x, y))
                    self.assertEqual(order > 0, x > 0, (layout['id'], std, x, y))
                    self.assertEqual(pins[pin_of[std]]['access_direction'], side)
                for sign in (1, -1):
                    for side in ('top', 'bottom'):
                        group = [(abs(o), std) for std, (s_, o) in layout['ports'].items() if o * sign > 0 and s_ == side]
                        ranks = sorted(r for r, unused in group)
                        self.assertEqual(ranks, list(range(1, len(group) + 1)), layout['id'])
                        xs = [abs(pins[pin_of[std]]['position'][0]) for unused, std in sorted(group)]
                        self.assertEqual(xs, sorted(xs), (layout['id'], group, xs))
        self.assertEqual(used, {(m, l['id']) for m, ls in layouts.items() for l in ls})   # every layout drawn

    def test_semantics_name_turn_dependent_cases(self):
        layouts = {e['id']: {l['id']: l for l in e['semantics']['port_layouts']} for e in flux_api.catalog()['structures']}
        self.assertEqual(layouts[MODEL]['same_side']['ports']['P'], ['bottom', -1])
        self.assertTrue(flux_api.eval_rule(layouts[MODEL]['same_side']['when'], {'turns': 3}, structure=MODEL))
        sem = flux_api.catalog()['semantics']
        if 'coplanar_transformer' in _pack_models():
            self.assertIn('even', sem['placement']['same_side_nested'])
            self.assertIn('same_side_nested legs side', [i['item'] for i in sem['inconsistencies']])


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

    def test_enabled_when_equals_existing_rules(self):
        """enabled_when = structures.field_applies x geometry.shielding_parameter_active x TAP switches."""
        rng = random.Random(7)
        models = flux_api._models()
        for model in MODELS:
            rules = flux_api.form_rules(model)
            schema = {f['name']: f for f in models[model]['parameter_schema']}
            for unused in range(300):
                values = dict(rules['defaults'])
                for field in rules['fields']:
                    if field.get('options'):
                        values[field['name']] = rng.choice(field['options'])
                    elif field['type'] == 'bool':
                        values[field['name']] = rng.random() < 0.5
                for field in rules['fields']:
                    name = field['name']
                    expected = structures.field_applies(schema[name], values) and \
                        geometry.shielding_parameter_active(name, values)
                    if name in flux_form.TAP_DETAIL_FIELDS:
                        expected = expected and structures.tap_enabled(values)
                    self.assertEqual(flux_api.eval_rule(field['enabled_when'], values), expected, (model, name, values))

    def test_form_rules_shape(self):
        for model in MODELS:
            rules = flux_api.form_rules(model)
            self.assertEqual(rules['schema'], 'flux.form_rules.v1')
            groups = [f['group'] for f in rules['fields']]
            rank = [g['id'] for g in rules['groups']]
            self.assertEqual(groups, sorted(groups, key=rank.index))
            self.assertEqual({f['name'] for f in rules['fields']}, set(rules['defaults']))
            self.assertIn('grammar', rules['expression_syntax'])
            self.assertTrue(rules['version']['catalog_sha256'])
        self.assertEqual(flux_api.form_rules(MODEL)['constraints'], [])
        with self.assertRaises(ValueError):
            flux_api.form_rules('no_such_structure')


def _first(rules, values):
    for constraint in rules['constraints']:
        if flux_api.eval_rule(constraint['when'], values) and (
                'require' not in constraint or not flux_api.eval_rule(constraint['require'], values)):
            return constraint['code']
    return None


class FormRulesVersusCheckTests(unittest.TestCase):
    def test_structure_has_no_combination_errors(self):
        rng = random.Random(5)
        rules = flux_api.form_rules(MODEL)
        self.assertEqual(rules['constraints'], [])
        for unused in range(150):
            p = {}
            for field in rules['fields']:
                if field.get('options'):
                    p[field['name']] = rng.choice(field['options'])
                elif field['type'] == 'bool':
                    p[field['name']] = rng.random() < 0.5
            out, combo = _check_combination_code({'model': MODEL, 'parameters': p})
            self.assertEqual(combo, [], p)

    def test_combination_rows_are_unconstrained(self):
        entry = next(e for e in flux_api.catalog()['structures'] if e['id'] == MODEL)
        self.assertTrue(entry['combinations'])
        for row in entry['combinations']:
            self.assertTrue(row['allowed'], row)
            self.assertEqual(row['turns'], 'any')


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

    def test_rules_are_plain_json(self):
        for model in MODELS:
            text = json.dumps(flux_api.form_rules(model), ensure_ascii=False, allow_nan=False)
            self.assertEqual(json.loads(text)['structure'], model)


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


class ApiRegressionTests(unittest.TestCase):
    """Regressions of the external UI API."""

    def test_returned_catalog_and_rules_are_not_shared(self):
        design = {'model': MODEL, 'parameters': {'turns': 2}}
        sha = flux_api.version()['catalog_sha256']
        rules = json.dumps(flux_api.form_rules(MODEL), sort_keys=True)
        checked = flux_api.check(design)
        self.assertTrue(checked['ok'])
        for value in (flux_api.catalog(), flux_api.form_rules(MODEL), flux_api.passive_registry()):
            _mutate(value)
        self.assertEqual(flux_api.version()['catalog_sha256'], sha)
        self.assertEqual(flux_api.catalog_sha256(flux_api.catalog()), sha)
        self.assertEqual(json.dumps(flux_api.form_rules(MODEL), sort_keys=True), rules)
        self.assertEqual(flux_api.check(design), checked)
        self.assertIsNone(flux_form.first_violation(MODEL, flux_api.form_values(MODEL, design['parameters'])))

    def test_string_numbers_are_normalized_like_check(self):
        model = MODEL
        p = dict(turns='2', width='8', center_tap=True, tap_lead='routed')
        out, combo = _check_combination_code({'model': model, 'parameters': p})
        self.assertEqual(combo, [])
        self.assertEqual(flux_api.form_values(model, p)['turns'], 2)
        self.assertEqual(flux_api.eval_rule({'param': 'turns', 'eq': 2}, p, structure=model), True)
        self.assertEqual(flux_api.eval_rule({'param': 'turns', 'eq': 2}, p), False)   # untyped: a string
        self.assertEqual(flux_form.normalize_value('8.5', 'float'), 8.5)
        self.assertEqual(flux_form.normalize_value('2.0', 'int'), 2)
        self.assertEqual(flux_form.normalize_value(True, 'int'), True)
        self.assertEqual(flux_form.normalize_value('abc', 'float'), 'abc')
        self.assertEqual(flux_form.normalize_value('', 'float'), None)

    def test_defaults_never_override_a_present_value(self):
        # defaults never override a present value, null included
        self.assertTrue(flux_api.eval_rule({'param': 'terminal_gap', 'eq': None},
                                           {'terminal_gap': None}, {'terminal_gap': 5}))
        self.assertTrue(flux_api.eval_rule({'param': 'turns', 'eq': 1}, {'turns': 1}, structure=MODEL))

    def test_sketch_nominal_from_the_resolved_technology(self):
        design = {'model': MODEL}
        path = ROOT / 'flux_nominal_technology.json'
        for technology in (None, str(path), path, json.loads(path.read_text())):
            out = flux_api.sketch(design, technology=technology)
            self.assertTrue(out['ok'], out['errors'])
            self.assertIs(out['nominal'], True, technology)
            self.assertEqual(out['nominal_technology']['layer_stack'], ['NM%d' % i for i in range(1, 7)])
        self.assertIs(flux_api.sketch(design, technology=GENERIC_A)['nominal'], False)
        self.assertIs(flux_api.sketch(design, technology=str(GENERIC_A_PATH))['nominal'], False)
        # valid nominal metals are kept, foreign ones replaced
        out = flux_api.sketch({'model': MODEL, 'layers': {'body': 'NM6'}, 'parameters': {'ring_enabled': False}})
        self.assertEqual(out['layers']['body'], 'NM6')
        self.assertNotIn('nominal_layers_ignored', [w['code'] for w in out['warnings']])

    def test_sketch_input_errors_are_structured(self):
        for design in ({'model': MODEL, 'layers': 123},
                       {'model': MODEL, 'layers': {'body': 5}},
                       {'model': MODEL, 'parameters': 'x'}, None, 7):
            for technology in (None, GENERIC_A):
                out = flux_api.sketch(design, technology=technology)
                self.assertFalse(out['ok'])
                self.assertIn(out['errors'][0]['code'], ('invalid_design', 'invalid_layer'))
                self.assertEqual(out['shapes'], {})
        out = flux_api.sketch({'model': MODEL}, technology={'no': 'layers'})
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'invalid_technology')

    def test_layer_stack_follows_layer_order(self):
        names = [layer['name'] for layer in GENERIC_A['layers']]
        normal = flux_api.sketch({'model': MODEL}, technology=GENERIC_A)
        reversed_tech = dict(copy.deepcopy(GENERIC_A), layers=list(reversed(copy.deepcopy(GENERIC_A['layers']))))
        flipped = flux_api.sketch({'model': MODEL}, technology=reversed_tech)
        self.assertTrue(flipped['ok'], flipped['errors'])
        self.assertEqual(normal['layer_stack'], names)
        self.assertEqual(flipped['layer_stack'], normal['layer_stack'])
        nominal = json.loads((ROOT / 'flux_nominal_technology.json').read_text())
        nominal['layers'].reverse()
        self.assertEqual(flux_api.sketch({'model': MODEL}, technology=nominal)['layer_stack'],
                         ['NM%d' % i for i in range(1, 7)])


FORBIDDEN = ('tkinter', '_tkinter', 'matplotlib', 'cadence', 'runtime_config', 'cell_lifecycle', 'app',
             'emx_adapter', 'emx_page', 'plugin_context', 'flux_doctor')

CHILD = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import flux_api

out = {}
out['version'] = flux_api.version()
out['catalog'] = len(flux_api.catalog()['structures'])
out['check'] = flux_api.check({'model': 'differential_inductor'})['ok']
s = flux_api.sketch({'model': 'differential_inductor'})
out['sketch'] = [s['ok'], s['nominal'], len(s['pins'])]
r = flux_api.sketch({'model': 'differential_inductor'}, technology=sys.argv[2])
out['sketch_real'] = [r['ok'], r['nominal']]
out['form'] = len(flux_api.form_rules('differential_inductor')['fields'])
out['extent'] = flux_api.extent({'model': 'differential_inductor'})['ok']
out['compat'] = flux_api.compat()['reference']
out['layouts'] = len(flux_api.feasible_layouts({'class': 'inductor', 'legs': [
    {'port': 'P', 'side': 'bottom', 'order': -1}, {'port': 'N', 'side': 'bottom', 'order': 1}]})['layouts'])
out['registry'] = len(flux_api.passive_registry()['structures'])
out['modules'] = sorted(sys.modules)
print(json.dumps(out))
'''


class ExternalImportTests(unittest.TestCase):
    def test_import_from_empty_cwd_loads_no_gui_or_native_modules(self):
        if _pack_models():
            self.skipTest(CORE_ONLY)
        with tempfile.TemporaryDirectory(prefix='flux_import_') as tmp:
            cwd, tmpdir = Path(tmp) / 'cwd', Path(tmp) / 'tmp'
            cwd.mkdir()
            tmpdir.mkdir()
            env = {key: value for key, value in os.environ.items() if key not in ('PYTHONPATH', 'PYTHONHOME')}
            env.update(TMPDIR=str(tmpdir), PYTHONDONTWRITEBYTECODE='1')
            env.pop('DISPLAY', None)
            done = subprocess.run([sys.executable, '-c', CHILD, str(ROOT), str(ROOT / 'tests' / 'fixtures' / 'generic_a.json')],
                                  cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr.decode())
            out = json.loads(done.stdout.decode().strip().splitlines()[-1])
            if (ROOT / '.git').exists():
                self.assertRegex(out['version']['commit'], r'^[0-9a-f]{40}$')
            self.assertEqual(out['catalog'], 1)
            self.assertTrue(out['check'])
            self.assertEqual(out['sketch'][:2], [True, True])
            self.assertEqual(out['sketch_real'], [True, False])
            self.assertTrue(out['extent'])
            self.assertIn('compat', out)
            self.assertGreater(out['layouts'], 0)
            self.assertEqual(out['registry'], 1)
            loaded = set(out['modules'])
            for name in FORBIDDEN:
                self.assertNotIn(name, loaded)
            self.assertFalse([m for m in loaded if m.startswith(('tkinter.', 'matplotlib.'))])
            self.assertEqual(list(cwd.iterdir()), [])          # nothing written into the caller's directory
            self.assertEqual(list(tmpdir.iterdir()), [])       # no temporary file or directory left behind

    def test_name_patterns_match_cadence(self):
        import backend
        import cadence
        import technology
        self.assertEqual(technology.NAME.pattern, cadence.NAME.pattern)
        self.assertEqual(backend.ROOT, cadence.ROOT)


if __name__ == '__main__':
    unittest.main()
