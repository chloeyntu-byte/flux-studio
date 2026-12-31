"""DS default requests (docs/FLUX_API.md 12): fmp main-repository discovery, automatic leg extension, default layers /
layers_filled, unequal legs."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
import flux_quick
import test_ds_presim as presim

CLEAN = {k: v for k, v in os.environ.items() if k not in ('FLUX_FMP_ROOT', 'FMP_ROOT')}


def _checkout(path, origin=None, branch='master'):
    (path / 'modelpack' / 'quick').mkdir(parents=True)
    (path / 'modelpack' / 'quick' / 'netmodel.py').write_text('')
    if origin is not None:
        (path / '.git').mkdir()
        (path / '.git' / 'config').write_text('[remote "origin"]\n\turl = %s\n' % origin)
        (path / '.git' / 'HEAD').write_text('ref: refs/heads/%s\n' % branch)
    return path


class AutoLegTests(unittest.TestCase):
    """quick_model(legs=None): the design's leg_length beyond fmp's built-in 5 um stub becomes the legs."""

    def run_model(self, design, fake=None, **kw):
        fake = fake or presim.FakeNetmodel()
        with presim._with_fmp(fake):
            out = flux_api.quick_model(design, f0_hz=1e10, **kw)
        return out, fake

    def test_inductor_leg_length_added(self):
        design = {'model': 'differential_inductor', 'parameters': {'leg_length': 45, 'pgs_enabled': False,
                                                                   'ring_enabled': False}}
        out, fake = self.run_model(design)
        self.assertEqual(out['status'], 'ok')
        used = out['legs_used']
        for port in ('P', 'N'):
            self.assertEqual(used[port]['length_um'], 40.0)
            self.assertEqual(used[port]['source'], 'auto_from_design_leg_length')
            self.assertEqual(used[port]['design_leg_length'], 45.0)
            self.assertEqual(used[port]['fmp_builtin'], 5.0)
        self.assertEqual(fake.calls[0]['legs']['length'], 40.0)
        self.assertEqual(out['legs_spec'], fake.calls[0]['legs'])
        # the digest still covers the design, not the legs
        self.assertEqual(out['design_sha256'], flux_api.design_digest(design))

    def test_explicit_legs_unchanged(self):
        design = {'model': 'differential_inductor', 'parameters': {'leg_length': 45, 'pgs_enabled': False,
                                                                   'ring_enabled': False}}
        out, fake = self.run_model(design, legs={'length_um': 130})
        self.assertEqual(out['legs_used']['P']['length_um'], 130.0)
        self.assertNotIn('source', out['legs_used']['P'])
        self.assertEqual(fake.calls[0]['legs']['length'], 130.0)

    def test_builtin_read_from_fmp_when_published(self):
        design = {'model': 'differential_inductor', 'parameters': {'leg_length': 45, 'pgs_enabled': False,
                                                                   'ring_enabled': False}}
        fake = presim.FakeNetmodel()
        fake.LEG_STUB_UM = 10
        out, _ = self.run_model(design, fake)
        self.assertEqual(out['legs_used']['P']['length_um'], 35.0)
        self.assertEqual(out['legs_used']['P']['fmp_builtin'], 10.0)

    def test_threshold_follows_the_digest_precision(self):
        base = {'model': 'differential_inductor', 'parameters': {'pgs_enabled': False, 'ring_enabled': False}}
        self.assertIsNone(flux_quick.auto_legs(5.0000000001, 5.0))
        self.assertEqual(flux_quick.auto_legs(5.000000002, 5.0), {'length_um': 2e-9})
        for leg_length in (5, 5.0000000001):
            out, fake = self.run_model(dict(base, parameters=dict(base['parameters'], leg_length=leg_length)))
            self.assertIsNone(fake.calls[0]['legs'], leg_length)
            self.assertIsNone(out['legs_used'])
        self.assertEqual(flux_api.design_digest(dict(base, parameters=dict(base['parameters'], leg_length=5))),
                         flux_api.design_digest(dict(base, parameters=dict(base['parameters'],
                                                                           leg_length=5.0000000001))))

    def test_auto_legs_never_make_a_modellable_design_fail(self):
        design = {'model': 'differential_inductor', 'parameters': {'leg_length': 45, 'pgs_enabled': False,
                                                                   'ring_enabled': False}}
        tech = str(ROOT / 'tests' / 'fixtures' / 'generic_d.json')

        class Strict(presim.FakeNetmodel):
            """fmp that does not know the PDK's metal name: refuses a leg spec that names it."""
            def model(self, structure, params, legs=None, **kw):
                if legs and legs.get('layer'):
                    return dict(schema='fmp.quick_model.v1', status='invalid_input', structure=structure,
                                reasons=["missing parameter '%s'" % legs['layer']])
                return super().model(structure, params, legs=legs, **kw)

        class NoLegs(presim.FakeNetmodel):
            def model(self, structure, params, legs=None, **kw):
                if legs:
                    return dict(schema='fmp.quick_model.v1', status='invalid_input', structure=structure,
                                reasons=['legs refused'])
                return super().model(structure, params, legs=legs, **kw)
        for fake, kept in ((Strict(), True), (NoLegs(), False)):
            out, _ = self.run_model(design, fake, technology=tech)
            self.assertEqual(out['status'], 'ok', out.get('reasons'))
            self.assertEqual(out['warnings'][-1]['code'], 'auto_legs_relaxed')
            self.assertEqual(bool(out['legs_spec']), kept)
            self.assertEqual(bool(out['legs_used']), kept)
        # explicit legs are never relaxed: the caller's answer stays invalid_input
        out, _ = self.run_model(design, Strict(), technology=tech, legs={'length_um': 40})
        self.assertEqual(out['status'], 'invalid_input')

    def test_sheet_resistances_beyond_float_range_count_as_missing(self):
        tech = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_d.json').read_text())
        for value in (-(10 ** 400), 10 ** 400, float('nan'), float('-inf'), 0, True, 'x'):
            next(l for l in tech['layers'] if l['name'] == 'M7')['sheet_resistance'] = value
            self.assertNotIn('M7', flux_quick._pdk_sheet_resistance(tech), value)
        next(l for l in tech['layers'] if l['name'] == 'M7')['sheet_resistance'] = 3
        self.assertEqual(flux_quick._pdk_sheet_resistance(tech)['M7'], 3.0)

    def test_real_fmp_pdk_with_unknown_metal_names(self):
        root, _ = flux_quick.fmp_root()
        try:
            import numpy  # noqa: F401
        except ImportError:
            root = None
        if root is None:
            self.skipTest('no model fitter checkout with numpy')
        design = {'model': 'differential_inductor', 'parameters': {'leg_length': 45, 'pgs_enabled': False,
                                                                   'ring_enabled': False}}
        out = flux_api.quick_model(design, technology=str(ROOT / 'tests' / 'fixtures' / 'generic_d.json'), f0_hz=1e10)
        self.assertNotEqual(out['status'], 'invalid_input', out.get('reasons'))

    def test_real_fmp_gets_the_extra_leg(self):
        root, _ = flux_quick.fmp_root()
        try:
            import numpy  # noqa: F401
        except ImportError:
            root = None
        if root is None:
            self.skipTest('no model fitter checkout with numpy')
        design = {'model': 'differential_inductor', 'parameters': {'turns': 2, 'inner_diameter': 150, 'leg_length': 25,
                                                                   'center_tap': True, 'pgs_enabled': False,
                                                                   'ring_enabled': False}}
        out = flux_api.quick_model(design, f0_hz=1e10)
        self.assertIn(out['status'], ('ok', 'fit_gate_failed', 'out_of_domain'), out.get('reasons'))
        self.assertEqual(out['legs_used']['P']['length_um'], 20.0)


TECH = str(ROOT / 'tests' / 'fixtures' / 'generic_d.json')


class ModifiedFollowsCanonicalTests(unittest.TestCase):
    def test_modified_follows_the_canonical_values(self):
        import ds_handoff
        base = {'model': 'differential_inductor', 'layers': {'body': 'M9'},
                'parameters': {'width': 8.0000000006, 'turns': 3}}
        moved = dict(base, parameters=dict(base['parameters'], width=8.0))
        self.assertEqual(ds_handoff.changed_keys(base, moved), ['width'])
        self.assertTrue(ds_handoff.record({'id': 'u'}, base, moved)['modified'])
        self.assertEqual(ds_handoff.changed_keys(base, base), [])


class ChangedKeysTests(unittest.TestCase):
    def test_an_explicit_default_is_no_change(self):
        import ds_handoff
        base = {'model': 'differential_inductor', 'parameters': {}}
        width = flux_api.canonical_design(base)['parameters']['width']
        explicit = dict(base, parameters={'width': width})
        self.assertEqual(ds_handoff.changed_keys(base, explicit), [])
        self.assertEqual(ds_handoff.changed_keys(base, dict(base, parameters={'width': width + 1})), ['width'])


class BaselineChangedKeysTests(unittest.TestCase):
    """changed_keys / modified against the baseline: the design Flux draws from what DS gave with no manual edit."""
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

    def test_a_tap_metal_filled_for_a_disabled_tap_is_no_change(self):
        given = {'model': 'differential_inductor', 'parameters': dict(self.SHIELDS), 'layers': {}}
        design, baseline = self.candidate(given)
        self.assertIn('tap', design['layers'])                      # the preview fills it in
        self.assertEqual(baseline['layers']['tap'], design['layers']['tap'])
        self.assertEqual(self.keys(given), [])
        # the same with a TAP metal DS wrote for a disabled TAP, and with a legacy ring_gap
        explicit = dict(given, layers={'tap': 'M5'})
        self.assertEqual(self.keys(explicit), [])
        legacy = dict(given, parameters=dict(self.SHIELDS, ring_gap=5))
        self.assertEqual(self.keys(legacy), [])
        # turning the TAP on changes the parameter only: the metal follows
        self.assertEqual(self.keys(given, params_edit={'center_tap': True}), ['center_tap'])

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
    """DS request 4: P/N legs and primary/secondary legs of different length (docs/FLUX_API.md 4b)."""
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


if __name__ == '__main__':
    unittest.main()
