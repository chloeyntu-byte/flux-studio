"""Default requests of the hand-off interface (docs/FLUX_API.md 12): default layers, canonical designs,
changed keys against the baseline, unequal legs."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
import test_core_ds_presim as presim

TECH = str(ROOT / 'tests' / 'fixtures' / 'generic_a.json')


class DefaultLayersTests(unittest.TestCase):
    def test_default_layers_are_the_library_defaults(self):
        import backend
        entry = flux_api._technology_entry(TECH)
        for model in ('differential_inductor',):
            full = flux_api.default_layers(model, TECH)
            roles = flux_api._models()[model]['layer_roles']
            library = backend.model_layer_defaults(entry, model)
            self.assertTrue(set(full) <= set(roles), model)
            for role in ('body', 'crossing', 'pgs', 'ring', 'ground_route'):
                self.assertEqual(full[role], library[role], (model, role))
            # a role the design names is never filled again
            self.assertNotIn('body', flux_api.default_layers(model, TECH, layers={'body': 'M8'}))
        with self.assertRaises(ValueError):
            flux_api.default_layers('nope', TECH)
        with self.assertRaises(ValueError):
            flux_api.default_layers('differential_inductor', None)

    def test_default_layers_overlay_gives_the_digest_of_the_drawn_design(self):
        import backend
        entry = flux_api._technology_entry(TECH)
        for model, params, given in (
                ('differential_inductor', {'pgs_enabled': False, 'ring_enabled': False}, {'body': 'M9'}),
                ('differential_inductor', {'center_tap': True}, {}),
                ('differential_inductor', {'center_tap': True}, {'body': 'M9', 'crossing': 'M7', 'tap': 'M6'})):
            ds_design = {'model': model, 'parameters': params, 'layers': given}
            roles = flux_api._models()[model]['layer_roles']
            complete = flux_api.normalize({'model': model, 'parameters': params})['parameters']
            flux_design = dict(ds_design, layers=backend.final_layers(entry, model, complete, given, roles),
                               library='L', cell='F_x')
            overlay = flux_api.default_layers(model, TECH, params, given)
            self.assertEqual(flux_api.design_digest(dict(ds_design, layers=dict(given, **overlay))),
                             flux_api.design_digest(flux_design), (model, given))
        plain = flux_api.default_layers('differential_inductor', TECH)
        self.assertNotIn('tap', plain)                     # the draft never carries the tap metal unless it is used
        self.assertIn('tap', flux_api.default_layers('differential_inductor', TECH, {'center_tap': True}))


class ModifiedFollowsCanonicalTests(unittest.TestCase):
    def test_modified_follows_the_canonical_values(self):
        import ds_handoff
        base = {'model': 'differential_inductor', 'layers': {'body': 'M9'},
                'parameters': {'width': 8.0000000006, 'turns': 3}}
        moved = dict(base, parameters=dict(base['parameters'], width=8.0))
        self.assertEqual(ds_handoff.changed_keys(base, moved), ['width'])
        self.assertTrue(ds_handoff.record({'id': 'u'}, base, moved)['modified'])
        self.assertEqual(ds_handoff.changed_keys(base, base), [])


class CanonicalIdempotenceTests(unittest.TestCase):
    def test_canonical_design_is_idempotent_and_the_digest_follows(self):
        import itertools
        for model in ('differential_inductor',):
            fields = [f['name'] for f in flux_api._models()[model]['parameter_schema']
                      if f.get('type') in ('float', 'int', None) or True]
            numbers = [f for f in flux_api._models()[model]['parameter_schema']
                       if isinstance(f.get('default'), (int, float)) and not isinstance(f.get('default'), bool)
                       or f['name'] == 'tap_lead_end']
            for field in numbers:
                default = field.get('default') or 0
                for delta in (0, 4e-10, -4e-10, 4.9e-10, 6e-10, 1e-9):
                    value = default + delta
                    design = {'model': model, 'parameters': {field['name']: value}}
                    try:
                        once = flux_api.canonical_design(design)
                    except ValueError:
                        continue
                    twice = flux_api.canonical_design(once)
                    self.assertEqual(once, twice, (model, field['name'], value))
                    self.assertEqual(flux_api.design_digest(once), flux_api.design_digest(design),
                                     (model, field['name'], value))
        self.assertTrue(fields)


class ChangedKeysTests(unittest.TestCase):
    def test_a_model_switch_reports_the_model_and_what_the_user_set(self):
        import ds_handoff
        base = flux_api.normalize({'model': 'differential_inductor', 'parameters': {}})
        other = dict(base, model='other_model')
        self.assertEqual(ds_handoff.changed_keys(base, other), ['model'])
        edited = dict(other, parameters=dict(other['parameters'], width=11))
        self.assertEqual(ds_handoff.changed_keys(base, edited), ['model', 'width'])

    def test_an_explicit_default_is_no_change(self):
        import ds_handoff
        base = {'model': 'differential_inductor', 'parameters': {}}
        width = flux_api.canonical_design(base)['parameters']['width']
        explicit = dict(base, parameters={'width': width})
        self.assertEqual(ds_handoff.changed_keys(base, explicit), [])
        self.assertEqual(ds_handoff.changed_keys(base, dict(base, parameters={'width': width + 1})), ['width'])


class BaselineChangedKeysTests(unittest.TestCase):
    """changed_keys / modified against the baseline: the design Flux draws from what the client gave with no manual edit."""
    SHIELDS = {'pgs_enabled': False, 'ring_enabled': False}

    def setUp(self):
        import backend
        self.backend = backend
        self.entry = flux_api._technology_entry(TECH)
        self.stack = [layer['name'] for layer in sorted(self.entry['layers'], key=lambda item: item['order'])]

    def candidate(self, given, params_edit=None, layer_edit=None, model=None):
        """What a campaign hands to the record: the GUI draft (import, or the model switch's defaults) with the
        sweep's edits on top and the TAP metal derived for it (backend.derive_tap_layer = resolve_candidate_layers)."""
        import ds_handoff
        model = model or given['model']
        baseline0 = ds_handoff.baseline_design(self.entry, model, None, given['model'], given['parameters'],
                                               given.get('layers'), None)
        params = dict(baseline0['parameters'], **(params_edit or {}))
        draft = ds_handoff.baseline_design(self.entry, model, params, given['model'], given['parameters'],
                                           given.get('layers'), None)
        layers = dict(draft['layers'], **(layer_edit or {}))
        design = {'model': model, 'parameters': params, 'layers': layers, 'library': '', 'cell': ''}
        if 'tap' not in (layer_edit or {}):
            design = self.backend.derive_tap_layer(design, self.entry)
        baseline = ds_handoff.baseline_design(self.entry, model, params, given['model'], given['parameters'],
                                              given.get('layers'))
        return design, baseline

    def keys(self, given, **edits):
        import ds_handoff
        design, baseline = self.candidate(given, **edits)
        return ds_handoff.changed_keys(None, design, baseline, given['model'])

    def forms(self):
        for model in flux_api._models():
            for params in ({}, dict(self.SHIELDS), dict(self.SHIELDS, ring_gap=5),
                           dict(self.SHIELDS, primary_turns=2, secondary_turns=2), {'center_tap': True},
                           {'primary_center_tap': True, 'secondary_center_tap': True}):
                for layers in ({}, {'body': 'M9'}):
                    yield {'model': model, 'parameters': params, 'layers': layers}

    def test_zero_edit_candidates_are_not_modified(self):
        import ds_handoff
        count = 0
        for given in self.forms():
            design, baseline = self.candidate(given)
            if baseline is None:
                continue
            record = ds_handoff.record({'id': 'u'}, None, design, given['layers'], given['parameters'], baseline,
                                       given['model'])
            self.assertEqual((record['changed_keys'], record['modified']), ([], False), given)
            count += 1
        self.assertGreater(count, 10)

    def test_a_manual_edit_reports_that_key(self):
        """Every parameter and every layer role edited alone: that key is reported; the keys Flux moves with it are
        (the baseline is compared, so a derived value that changed with it would be reported too)."""
        checked = 0
        for model in flux_api._models():
            given = {'model': model, 'parameters': dict(self.SHIELDS), 'layers': {}}
            params = flux_api.normalize(given, stored=True)['parameters']
            for field in flux_api._models()[model]['parameter_schema']:
                name, current = field['name'], params.get(field['name'], field.get('default') if field.get('options') else None)
                if field.get('options'):
                    values = [o for o in field['options'] if o != current][:1]
                elif isinstance(field.get('default'), bool) or isinstance(current, bool):
                    values = [not bool(current)]
                else:
                    low, high = field.get('min', 0), field.get('max', 5000)
                    base = current if isinstance(current, (int, float)) else (field.get('default') or low)
                    values = [min(max(base + 1, low), high)]
                for value in values:
                    if value == current:
                        continue
                    keys = self.keys(given, params_edit={name: value})
                    # Flux moves nothing else with it here (a TAP metal follows the candidate's own switches in the
                    # baseline); were a derived value to change with it, the baseline comparison would report that too
                    self.assertEqual(keys, [name], (model, name))
                    checked += 1
            normalized = self.backend.normalize_design(dict(model=model, parameters=params, layers={}, library='', cell=''))
            auto = self.backend.effective_layers(normalized, self.entry)
            for role in flux_api._models()[model]['layer_roles']:
                if role not in auto or not self.backend.role_active(model, role, params):
                    continue
                other = next(m for m in self.stack if m != auto[role])
                self.assertEqual(self.keys(given, layer_edit={role: other}), ['layers.' + role], (model, role))
                checked += 1
        self.assertGreater(checked, 15)

    def test_a_tap_metal_filled_for_a_disabled_tap_is_no_change(self):
        given = {'model': 'differential_inductor', 'parameters': dict(self.SHIELDS), 'layers': {}}
        design, baseline = self.candidate(given)
        self.assertIn('tap', design['layers'])                      # the preview fills it in
        self.assertEqual(baseline['layers']['tap'], design['layers']['tap'])
        self.assertEqual(self.keys(given), [])
        # the same with a TAP metal the client wrote for a disabled TAP, and with a legacy ring_gap
        explicit = dict(given, layers={'tap': 'M5'})
        self.assertEqual(self.keys(explicit), [])
        legacy = dict(given, parameters=dict(self.SHIELDS, ring_gap=5))
        self.assertEqual(self.keys(legacy), [])
        # turning the TAP on changes the parameter only: the metal follows
        self.assertEqual(self.keys(given, params_edit={'center_tap': True}), ['center_tap'])

    def test_given_values_are_the_baseline_of_the_same_model(self):
        given = {'model': 'differential_inductor', 'parameters': dict(self.SHIELDS, width=9),
                 'layers': {'crossing': 'M6'}}
        self.assertEqual(self.keys(given), [])                  # what the client gave is no manual edit
        self.assertEqual(self.keys(given, params_edit={'width': 10}), ['width'])
        self.assertEqual(self.keys(given, layer_edit={'crossing': 'M7'}), ['layers.crossing'])

    def test_disabling_a_given_tap_reports_only_the_switch(self):
        import ds_handoff
        given = {'model': 'differential_inductor', 'parameters': dict(self.SHIELDS, center_tap=True),
                 'layers': {'tap': 'M6'}}
        draft = ds_handoff.baseline_design(self.entry, given['model'], None, given['model'], given['parameters'],
                                           given['layers'], None)
        self.assertEqual(draft['layers']['tap'], 'M6')
        params = dict(draft['parameters'], center_tap=False)
        candidate = dict(model=given['model'], parameters=params, layers=dict(draft['layers']))   # the metal stays
        baseline = ds_handoff.baseline_design(self.entry, given['model'], params, given['model'], given['parameters'],
                                              given['layers'], None)
        self.assertEqual(ds_handoff.changed_keys(None, candidate, baseline, given['model']), ['center_tap'])

    def test_the_restored_draft_is_the_import_snapshot_not_a_later_edit(self):
        import ds_handoff
        model = 'differential_inductor'
        snapshot = {model: {'parameters': {'width': 9}, 'layers': {},
                            'leg_pins': {'L1': [{'name': 'P1x', 'ratio': 0.0, 'length': 1.0}]}}}
        # no saved draft was restored: nothing, whatever was saved since
        self.assertIsNone(ds_handoff.switch_baseline_draft(snapshot, {}, model))
        self.assertIsNone(ds_handoff.switch_baseline_draft(snapshot, {model: None}, model))
        # a draft was restored: the snapshot's copy, which later edits cannot reach
        saved = {model: {'parameters': {'width': 11}, 'layers': {}}}
        used = ds_handoff.switch_baseline_draft(snapshot, saved, model)
        self.assertEqual(used['parameters']['width'], 9)
        used['parameters']['width'] = 1
        self.assertEqual(snapshot[model]['parameters']['width'], 9)

    def test_changed_keys_exist_exactly_when_the_digest_differs(self):
        import ds_handoff
        checked = {'same': 0, 'different': 0}
        for given in self.forms():
            variants = [{}, {'params_edit': {'center_tap': True}}, {'layer_edit': {'body': 'M3'}}]
            for model in (None, 'differential_inductor'):
                for edits in variants:
                    design, baseline = self.candidate(given, model=model, **edits)
                    if baseline is None:
                        continue
                    keys = [k for k in ds_handoff.changed_keys(None, design, baseline, given['model']) if k != 'model']
                    differs = flux_api.design_digest(design) != flux_api.design_digest(baseline)
                    self.assertEqual(bool(keys), differs, (given, model, edits, keys))
                    checked['different' if differs else 'same'] += 1
        self.assertGreater(checked['same'], 5)
        self.assertGreater(checked['different'], 5)


class CompatibilityNotesTests(unittest.TestCase):
    def test_documented_boundary_behaviour(self):
        # ring_extent null on a disabled ring and a value below the rounding threshold are the default now
        self.assertEqual(flux_api.design_digest({'model': 'differential_inductor', 'parameters': {'tap_lead_end': 4e-10}}),
                         flux_api.design_digest({'model': 'differential_inductor'}))
        # a leg pin length that rounds to zero has no canonical form: the record refuses it
        design = {'model': 'differential_inductor', 'leg_pins': {'L1': [{'name': 'PA', 'length': 4e-10}]}}
        with self.assertRaises(ValueError):
            flux_api.canonical_design(design)


class ImportReportGivenCanonicalTests(unittest.TestCase):
    def test_import_report_carries_given_and_canonical_not_overlays(self):
        controller = presim.HandoffImportTests().controller()
        source = presim._handoff(layers={'body': 'M4'})
        report = presim.HandoffImportTests()._apply(controller, source)
        for removed in ('params_filled', 'layers_filled', 'leg_pins_filled'):
            self.assertNotIn(removed, report)
        self.assertEqual(report['given']['layers'], {'body': 'M4'})
        self.assertEqual(report['given']['parameters'], {'width': 7.5, 'turns': 3})
        applied = controller.collect_design()
        self.assertEqual(report['canonical']['layers'], {r: m for r, m in applied['layers'].items() if m})
        self.assertEqual(controller.ds_given_layers, {'body': 'M4'})
        self.assertEqual(controller.ds_given_parameters, {'width': 7.5, 'turns': 3})


class UnequalLegTests(unittest.TestCase):
    """P/N legs of different length (docs/FLUX_API.md 4b)."""
    LAYERS = {'body': 'M9', 'crossing': 'M8'}

    def test_single_design_leg_pins_move_the_pins_not_the_metal(self):
        design = {'model': 'differential_inductor', 'layers': self.LAYERS,
                  'parameters': {'leg_length': 80, 'pgs_enabled': False, 'ring_enabled': False},
                  'leg_pins': {'L1': [{'name': 'PA', 'from_root_um': 30, 'length': 2}],
                               'L2': [{'name': 'PB', 'from_root_um': 60, 'length': 2}]}}
        built = flux_api.generate(design, TECH, include_geometry=False)
        self.assertTrue(built['ok'], built['errors'])
        pins = {p['name']: p for p in built['pins']}
        legs = built['metrics']['leg_pins']['legs']
        self.assertEqual(legs['L1'], legs['L2'])                 # one leg_length: the metal legs stay equal
        rows = {p['name']: p for p in built['metrics']['leg_pins']['pins']}
        self.assertAlmostEqual(abs(pins['PA']['center'][1] - pins['PB']['center'][1]), 30.0, places=3)
        # the pin of the shorter leg sits 30 um earlier on its leg
        self.assertLess(abs(pins['PA']['center'][1]), abs(pins['PB']['center'][1]))
        self.assertEqual((rows['PA']['from_root'], rows['PB']['from_root']), (30.0, 60.0))
        # `at` (a point on the leg) gives the same placement
        by_point = dict(design, leg_pins={'L1': [{'name': 'PA', 'at': pins['PA']['center'], 'length': 2}],
                                          'L2': [{'name': 'PB', 'at': pins['PB']['center'], 'length': 2}]})
        again = {p['name']: p for p in flux_api.generate(by_point, TECH, include_geometry=False)['pins']}
        self.assertEqual(again['PA']['center'], pins['PA']['center'])
        self.assertEqual(again['PB']['center'], pins['PB']['center'])
        # a pin beyond the common leg: error with the needed length, or extend_legs lengthens both legs
        far = dict(design, leg_pins={'L1': [{'name': 'PA', 'from_root_um': 30, 'length': 2}],
                                     'L2': [{'name': 'PB', 'from_root_um': 150, 'length': 2}]})
        bad = flux_api.generate(far, TECH, include_geometry=False)
        self.assertIn('leg_pin_beyond_leg', [e['code'] for e in bad['errors']])
        grown = flux_api.generate(far, TECH, include_geometry=False, extend_legs=True)
        self.assertTrue(grown['ok'], grown['errors'])
        grown_legs = grown['metrics']['leg_pins']['legs']
        self.assertEqual(grown_legs['L1'], grown_legs['L2'])

    def test_per_leg_lengths_through_passive_generate(self):
        kw = dict(technology=TECH, layers=self.LAYERS, pgs={'enabled': False}, ring={'enabled': False})

        def pin(name):
            return [{'name': name, 'ratio': 0, 'length': 2}]
        out = flux_api.passive_generate('inductor', 'differential_inductor', {},
                                        legs={'P': {'length': 60, 'pins': pin('PP')},
                                              'N': {'length': 120, 'pins': pin('PN')}}, **kw)
        self.assertTrue(out['ok'], out['errors'])
        lengths = {item['leg']: item['length_um'] for item in out['legs']}
        self.assertEqual(lengths, {'L1': 60.0, 'L2': 120.0})
        pins = {p['name']: p for p in out['pins']}
        roots = {item['leg']: item['root'] for item in out['legs']}
        self.assertAlmostEqual(abs(pins['PP']['center'][1] - roots['L1'][1]), 60 - 1, places=3)
        self.assertAlmostEqual(abs(pins['PN']['center'][1] - roots['L2'][1]), 120 - 1, places=3)


if __name__ == '__main__':
    unittest.main()
