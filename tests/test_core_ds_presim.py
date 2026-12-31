"""Hand-off and pre-simulation interface of Flux (docs/FLUX_API.md 12): design_digest, the quick_model contract,
ds.flux_handoff.v1, the --design launch argument and the single-design EMX port contract."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
from core_only import setUpModule  # noqa: F401,E402


def _pack_models():
    """Structure-pack models registered in this run (packs/ or FLUX_PACKS); the core alone has none."""
    import backend
    return {item['id'] for item in backend.models()} - {'differential_inductor'}


def _unloaded(models=('octagonal_inductor', 'coplanar_transformer', 'stacked_transformer')):
    return [model for model in models if model not in _pack_models()]


CORE_ONLY = 'structure packs are loaded: this check covers the core alone'


class DesignDigestTests(unittest.TestCase):
    def test_canonical_form(self):
        base = {'model': 'differential_inductor', 'parameters': {}}
        same = [{'model': 'differential_inductor', 'parameters': {'width': '8', 'turns': 2.0, 'tap_lead_end': None},
                 'library': 'X', 'cell': 'y', 'structure': 'layout'},
                {'model': 'differential_inductor', 'parameters': {'width': 8, 'turns': '2'}, 'layers': {}},
                dict(flux_api.normalize(base), library='other')]
        digest = flux_api.design_digest(base)
        self.assertRegex(digest, r'^[0-9a-f]{64}$')
        for design in same:
            self.assertEqual(flux_api.design_digest(design), digest, design)
        for change in ({'width': 8.5}, {'turns': 3}, {'center_tap': True}, {'pgs_enabled': False}):
            self.assertNotEqual(flux_api.design_digest(dict(base, parameters=change)), digest, change)
        self.assertNotEqual(flux_api.design_digest(dict(base, layers={'body': 'M9'})), digest)
        canon = flux_api.canonical_design(same[0])
        self.assertEqual(set(canon), {'schema', 'model', 'parameters', 'layers'})
        self.assertIsInstance(canon['parameters']['width'], float)
        self.assertIsInstance(canon['parameters']['turns'], int)
        self.assertNotIn('tap_lead_end', canon['parameters'])
        with self.assertRaises(ValueError):
            flux_api.design_digest({'model': 'nope'})

    def test_pure(self):
        design = {'model': 'differential_inductor', 'parameters': {'turns': '2'}, 'library': 'L'}
        frozen = copy.deepcopy(design)
        flux_api.design_digest(design)
        self.assertEqual(design, frozen)


class QuickModelWithoutFitterTests(unittest.TestCase):
    """Without a model fitter quick_model keeps its result shape and never raises."""

    def setUp(self):
        no_fitter = mock.patch.dict(os.environ, {'FLUX_FMP_ROOT': ''})      # named but empty: no search
        no_fitter.start()
        self.addCleanup(no_fitter.stop)

    def test_unavailable_status_keeps_the_contract(self):
        design = {'model': 'differential_inductor', 'parameters': {'turns': 2}}
        out = flux_api.quick_model(design, f0_hz=1e10)
        self.assertEqual(out['status'], 'fmp_unavailable')
        self.assertEqual(out['schema'], 'flux.quick_model.v1')
        self.assertEqual(out['design_sha256'], flux_api.design_digest(design))
        self.assertEqual(out['structure'], 'differential_inductor')
        self.assertTrue(out['reasons'])
        self.assertEqual(out['errors'][0]['code'], 'fmp_unavailable')

    def test_invalid_input_is_reported_not_raised(self):
        for bad in ({'model': 'differential_inductor', 'layers': 1}, {'model': 'nope'},
                    {'model': 'differential_inductor', 'parameters': {'width': 'oops'}}):
            out = flux_api.quick_model(bad, f0_hz=1e10)
            self.assertEqual(out['status'], 'invalid_input', bad)
            self.assertTrue(out['errors'], bad)
        # a design of a structure that is not loaded is also an input error, never an exception
        for model in _unloaded(('octagonal_inductor',)):
            self.assertEqual(flux_api.quick_model({'model': model}, f0_hz=1e10)['status'], 'invalid_input')

    def test_same_digest_for_equal_designs(self):
        base = {'model': 'differential_inductor', 'parameters': {'width': 8, 'turns': 2}}
        again = {'model': 'differential_inductor', 'parameters': {'width': '8.0', 'turns': '2'}}
        a = flux_api.quick_model(base, f0_hz=1e10, legs={'length_um': 50})
        b = flux_api.quick_model(again, f0_hz=1e10, legs={'length_um': '50'})
        self.assertEqual(a['design_sha256'], b['design_sha256'])
        self.assertEqual(a['status'], b['status'])


# ---------------------------------------------------------------------------------------------------------------------
# ds.flux_handoff.v1, app.py --design, EMX port contract

def _handoff(parameters=None, layers=None, library='DS_EM_proj', cell='L_TANK_ab12cd34'):
    return {'schema': 'ds.flux_handoff.v1',
            'design': {'model': 'differential_inductor', 'parameters': parameters or {'width': 7.5, 'turns': 3},
                       'layers': layers or {'body': 'M4', 'crossing': 'M3'}, 'library': library, 'cell': cell},
            'ds_handoff': {'id': 'u-1', 'magnet': 'L_TANK', 'class': 'inductor', 'realized_design_sha256': 'abc',
                           'legs': {'mode': 'estimate', 'length_um': {'P': 130, 'N': 130}},
                           'expected_ports': {'roles': ['P', 'N'], 'pins': ['L1', 'L2'],
                                              'protocol': 'fixed_ground_pins'}}}


class HandoffImportTests(unittest.TestCase):
    def controller(self):
        from test_ui_passive_models import passive_ui
        controller = passive_ui('differential_inductor')
        controller.vars['library'].set('ExampleDesign')
        return controller

    def _apply(self, controller, source):
        with mock.patch('backend.normalize_design', side_effect=copy.deepcopy), \
                mock.patch.object(controller, 'switch_model'), mock.patch.object(controller, '_save_body_draft'), \
                mock.patch.object(controller, 'invalidate'):
            return controller.apply_design(source)

    def test_handoff_design_only_and_import_report(self):
        controller = self.controller()
        source = _handoff(parameters={'width': '7.5', 'turns': 3, 'bogus': 1, 'leg_length': 130},
                          layers={'body': 'M4', 'crossing': 'M3', 'secondary': 'M2'})
        report = self._apply(controller, source)
        self.assertEqual(controller.vars['width'].get(), 7.5)
        self.assertEqual(controller.vars['turns'].get(), 3)
        self.assertEqual(report['schema'], 'flux.import_report.v1')
        # the test UI schema has no leg_length: unknown to this model -> dropped, like bogus
        self.assertEqual(report['dropped'], ['bogus', 'leg_length', 'layers.secondary'])
        self.assertEqual(report['coerced']['width'], ['7.5', 7.5])
        self.assertIn('inner_diameter', report['filled'])
        self.assertEqual(report['library'], {'requested': 'DS_EM_proj', 'used': 'ExampleDesign'})
        self.assertEqual(report['ds_handoff']['id'], 'u-1')
        self.assertEqual(controller.ds_handoff['magnet'], 'L_TANK')
        self.assertEqual(controller.ds_handoff_base, controller.collect_design())
        self.assertRegex(report['flux_design_sha256'] or '', r'^[0-9a-f]{64}$')

    def test_plain_load_json_reports_dropped_and_ends_the_handoff(self):
        controller = self.controller()
        self._apply(controller, _handoff())
        design = controller.collect_design()
        design['parameters']['unknown_key'] = 5            # formerly dropped without a word
        report = self._apply(controller, {'schema': 'tfgen.design.v2', 'design': design})
        self.assertEqual(report['dropped'], ['unknown_key'])
        self.assertIsNone(controller.ds_handoff)

    def test_load_file_without_library_waits(self):
        controller = self.controller()
        controller.context = None
        with tempfile.TemporaryDirectory(prefix='flux_handoff_') as tmp:
            path = Path(tmp) / 'h.json'
            path.write_text(json.dumps(_handoff()))
            self.assertIsNone(controller.load_design_file(str(path)))
            self.assertEqual(controller.pending_design, str(path))
            self.assertIn('Missing', controller.status.get())
            self.assertIn('design library', controller.status.get())

    def test_record_digest_and_changed_keys(self):
        import ds_handoff
        base = {'model': 'differential_inductor', 'parameters': {'width': 7.5, 'turns': 3}, 'layers': {'body': 'M4'},
                'library': 'L', 'cell': 'c'}
        same = ds_handoff.record({'id': 'u'}, base, dict(base, cell='F_x'))
        self.assertEqual((same['modified'], same['changed_keys']), (False, []))
        self.assertEqual(same['flux_design_sha256'], flux_api.design_digest(base))
        self.assertEqual(same['flux_cell'], 'F_x')
        moved = ds_handoff.record({'id': 'u'}, base, dict(base, parameters=dict(base['parameters'], width=8),
                                                          layers={'body': 'M5'}))
        self.assertEqual((moved['modified'], moved['changed_keys']), (True, ['width', 'layers.body']))
        self.assertNotEqual(moved['flux_design_sha256'], same['flux_design_sha256'])
        with self.assertRaises(ValueError):
            ds_handoff.unwrap({'schema': 'ds.flux_handoff.v1', 'design': {'parameters': {}}})


class HandoffCampaignTests(unittest.TestCase):
    def test_candidate_and_job_carry_the_handoff(self):
        from test_campaign_metadata import diff_inductor_source, run_mocked
        source = diff_inductor_source()
        handoff = _handoff()['ds_handoff']
        source['ds_handoff'] = copy.deepcopy(handoff)
        import emx_campaign
        # the app's base is the full applied draft (collect_design)
        source['ds_handoff_base'] = emx_campaign.complete_parameters(copy.deepcopy(source['design']), source['fields'])
        with tempfile.TemporaryDirectory(prefix='flux_handoff_') as tmp:
            campaign, rows = run_mocked(tmp, source, [])
            self.assertEqual(rows[0]['status'], 'completed', rows[0].get('error'))
            candidate = json.loads((Path(tmp) / (rows[0]['id'] + '-candidate.json')).read_text())
            record = candidate['design']['ds_handoff']
            for key, value in handoff.items():
                self.assertEqual(record[key], value)              # the client fields unchanged
            plain = {k: v for k, v in candidate['design'].items() if k != 'ds_handoff'}
            self.assertEqual(record['flux_design_sha256'], flux_api.design_digest(plain))
            self.assertFalse(record['modified'])
            self.assertEqual(record['changed_keys'], [])
            replay = json.loads((Path(tmp) / rows[0]['id'] / 'manual-replay.json').read_text())
            self.assertEqual(replay['inputs']['ds_handoff'], record)

    def test_check_inputs_skips_records(self):
        import emx_adapter
        with tempfile.TemporaryDirectory(prefix='flux_inputs_') as tmp:
            path = Path(tmp) / 'p'
            path.write_text('x')
            job = {'inputs': {'process_file': {'path': str(path), 'sha256': emx_adapter._hash(str(path))},
                              'ds_handoff': {'id': 'u'}}}
            emx_adapter._check_inputs(job)
            job['inputs']['process_file']['sha256'] = '0'
            with self.assertRaises(ValueError):
                emx_adapter._check_inputs(job)


class LaunchArgumentTests(unittest.TestCase):
    def test_design_argument_uses_the_load_json_path(self):
        import app
        root = mock.Mock()
        with mock.patch.object(app.tk, 'Tk', return_value=root), mock.patch.object(app, 'TransformerApp') as cls:
            app.main(['--design', '/tmp/x.json'])
        root.after.assert_called_once_with(0, cls.return_value.load_design_file, '/tmp/x.json', True)
        root.mainloop.assert_called_once()
        with mock.patch.object(app.tk, 'Tk', return_value=root), mock.patch.object(app, 'TransformerApp'):
            root.reset_mock()
            app.main([])
        root.after.assert_not_called()


class EmxPortContractTests(unittest.TestCase):
    """Port convention against the single-design EMX contract (emx_adapter.port_contract on drawn pins)."""

    def test_roles_reference_and_order(self):
        import emx_adapter
        import emx_campaign
        import passive_registry as reg
        tech = flux_api._nominal_technology()
        model = 'differential_inductor'
        cases = [dict(turns=t, inner_diameter=150) for t in (1, 2, 3, 4)]
        orders = set()
        for params in cases:
            for tap in ({}, {'center_tap': True}):
                for shields in ({'pgs_enabled': False, 'ring_enabled': False},
                                {'pgs_enabled': True, 'ring_enabled': False}):
                    built = flux_api.generate({'model': model, 'parameters': dict(params, **tap, **shields)}, tech)
                    if not built['ok']:
                        continue
                    contract = emx_adapter.port_contract(built['geometry'])
                    self.assertEqual(contract['protocol'], 'fixed_ground_pins')
                    self.assertTrue(contract['reference'].startswith('proc stack-bottom reference'))
                    self.assertTrue(set(contract['grounds']) <= {'GND_PGS', 'GND_RING'})
                    driven = [d['solver_name'] for d in contract['definitions'] if d['driven']]
                    self.assertEqual(contract['included'], driven)
                    self.assertFalse({d['pin'] for d in contract['definitions'] if d['solver_name'] in driven}
                                     & set(contract['grounds']))
                    order = emx_campaign.snp_port_order(contract)
                    # the Touchstone order is the order the pins are emitted (one port per pin name, TAP included)
                    emitted = []
                    for pin in built['pins']:
                        if pin['name'] not in emitted and pin['name'] not in contract['grounds']:
                            emitted.append(pin['name'])
                    self.assertEqual(order, emitted)
                    roles = [emx_campaign.port_role(label) for label in order]
                    table = reg.port_table(model)
                    expected = {std for std, item in table.items() if item['pin'] in order}
                    self.assertEqual(set(roles), expected)
                    self.assertEqual(roles[:2], ['P', 'N'])
                    orders.add(tuple(order))
        self.assertTrue(orders)


class InputAndPinTests(unittest.TestCase):
    def test_frozen_inputs_strict_and_handoff_exempt_by_name(self):
        """a frozen entry without path / sha256 stops the job; handoff is a record even with a path."""
        import emx_adapter
        with tempfile.TemporaryDirectory(prefix='flux_inputs_') as tmp:
            path = Path(tmp) / 'p'
            path.write_text('x')
            good = {'path': str(path), 'sha256': emx_adapter._hash(str(path))}
            emx_adapter._check_inputs({'inputs': {'process_file': good,
                                                  'ds_handoff': {'path': 'not-a-frozen-input', 'id': 'u'}}})
            for broken in ({'sha256': 'abc'}, {'path': str(path)}, 'x', None):
                with self.assertRaises(ValueError, msg=broken):
                    emx_adapter._check_inputs({'inputs': {'process_file': good, 'source_oa_0': broken}})
            with self.assertRaises(ValueError):
                emx_adapter._check_inputs({'inputs': {'process_file': dict(good, sha256='0' * 64)}})

    def test_handoff_keeps_leg_pins_and_reports_pin_changes(self):
        """design.leg_pins survives the hand-off import, is in the digest and in changed_keys."""
        import ds_handoff
        controller = HandoffImportTests().controller()
        pins = {'L1': [{'name': 'ALT', 'ratio': 0.4, 'length': 1.0}]}
        source = _handoff()
        source['design']['leg_pins'] = copy.deepcopy(pins)
        report = HandoffImportTests()._apply(controller, source)
        self.assertEqual(controller.leg_pins_draft, pins)
        self.assertNotIn('leg_pins', report['dropped'])
        self.assertNotIn('leg_pins', report['coerced'])
        applied = controller.collect_design()
        self.assertEqual(applied['leg_pins'], pins)
        with mock.patch('backend.normalize_design', side_effect=copy.deepcopy):   # as during the import
            self.assertEqual(report['flux_design_sha256'], flux_api.design_digest(applied))
        bare = dict(applied)
        bare.pop('leg_pins')
        self.assertNotEqual(flux_api.design_digest(bare), flux_api.design_digest(applied))   # pins are in the digest
        moved = copy.deepcopy(applied)
        moved['leg_pins']['L1'][0]['ratio'] = 0.6
        record = ds_handoff.record({'id': 'u'}, applied, moved)
        self.assertEqual((record['modified'], record['changed_keys']), (True, ['leg_pins']))
        self.assertEqual(ds_handoff.changed_keys(applied, dict(applied, model='other_model')), ['model'])
        self.assertEqual(ds_handoff.import_report({'model': 'differential_inductor', 'parameters': {},
                                                   'leg_pins': pins}, set(), set(), {}, {'parameters': {}})['dropped'],
                         ['leg_pins'])

    def test_digest_signed_zero_and_invalid_numbers(self):
        """-0.0 == 0.0; a number field that does not convert gives no digest."""
        base = {'model': 'differential_inductor', 'parameters': {'terminal_gap': 0.0}}
        self.assertEqual(flux_api.design_digest(base),
                         flux_api.design_digest({'model': 'differential_inductor',
                                                 'parameters': {'terminal_gap': -0.0}}))
        self.assertEqual(flux_api.design_digest(base),
                         flux_api.design_digest({'model': 'differential_inductor',
                                                 'parameters': {'terminal_gap': '-0'}}))
        for value in ('oops', 'nan', 'inf', True):
            with self.assertRaises(ValueError, msg=value):
                flux_api.design_digest({'model': 'differential_inductor', 'parameters': {'terminal_gap': value}})

    def test_numbers_read_like_the_digest(self):
        """leg_pins ratio -0.0 == 0.0; integers beyond float give ValueError, not OverflowError."""
        import ds_handoff
        base = {'model': 'differential_inductor', 'parameters': {'turns': 2, 'inner_diameter': 150, 'width': 8,
                                                                 'pgs_enabled': False, 'ring_enabled': False},
                'layers': {'body': 'M9', 'crossing': 'M8'}}
        zero = [flux_api.design_digest(dict(base, leg_pins={'L1': [{'name': 'ALT', 'ratio': r, 'length': 1.0}]}))
                for r in (-0.0, 0.0)]
        self.assertEqual(zero[0], zero[1])
        huge = dict(base, parameters=dict(base['parameters'], width=10 ** 400))
        with self.assertRaises(ValueError):
            flux_api.design_digest(huge)
        record = ds_handoff.record({'id': 'u'}, base, huge)
        self.assertIsNone(record['flux_design_sha256'])
        self.assertTrue(record['modified'])
        self.assertEqual(flux_api.quick_model(huge, f0_hz=1e10)['status'], 'invalid_input')
