"""DS pre-simulation / EM import, Flux part (docs/FLUX_API.md 12): design_digest, quick_model, ds.flux_handoff.v1,
switch_structure without an interface, the single-design EMX port contract."""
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
import flux_quick

HH = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_d.json').read_text())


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

class PackError(RuntimeError):
    pass


KEEP = object()


class FakeNetmodel:
    """A stand-in for modelpack.quick.netmodel with the fmp M1 contract (fmp.quick_model.v1)."""

    def __init__(self, structures=('differential_inductor', 'coplanar_transformer'), status='ok', raises=None,
                 schema=None, terminals=None, spectre=None, keep_schema=True):
        self.structures, self.status, self.raises = structures, status, raises
        self.schema = KEEP if keep_schema else schema
        self.terminals, self.spectre = terminals, spectre
        self.calls = []

    def model(self, structure, params, f_hz=None, legs=None, f0=None, sense=None, pack=None, layers=None, name=None,
              gate=None):
        self.calls.append(dict(structure=structure, params=params, f_hz=f_hz, legs=legs, f0=f0, sense=sense,
                               layers=layers, name=name))
        if self.raises:
            raise self.raises
        out = dict(schema='fmp.quick_model.v1', status='ok', structure=structure, params_sha256='p' * 64,
                   fmp=dict(commit='f' * 40, dirty=False), pack=dict(path='/pack', manifest_sha256='m' * 64),
                   reasons=[], uncertainty={'L_p50': 0.01, 'L_p90': 0.03, 'Q_p50': 0.05, 'Q_p90': 0.126})
        if structure not in self.structures:
            out.update(status='unsupported_structure', reasons=['no quick model; no substitute is used'])
            return out
        n = len(f_hz or [f0])
        if structure in ('coplanar_transformer', 'stacked_transformer'):
            out.update(**{'class': 'transformer'}, sense=sense, k=[0.7 * (sense or 1)] * n,
                       transformer=dict(L1_h=[1e-9] * n, L2_h=[1.1e-9] * n, Q1=[10.0] * n, Q2=[11.0] * n,
                                        k=[0.7 * (sense or 1)] * n))
            terminals = ['P1', 'P2', 'S1', 'S2'] + [t for t, k in (('PCT', 'primary_center_tap'),
                                                                ('SCT', 'secondary_center_tap')) if params.get(k)]
        else:
            out.update(**{'class': 'inductor'}, L_h=[4.5e-10] * n, Q=[32.7] * n)
            terminals = ['P', 'N'] + (['CT'] if params.get('center_tap') else [])
        terminals = self.terminals or terminals + ['SUB']
        subckt = name or 'fmpq_dind'
        out['at_f0'] = dict(f_hz=f0, L_h=4.5e-10)
        out['network'] = dict(topology='sym_pi_skin_ct', terminals=terminals, elements={'L0': 4e-10, 'k': 0.45},
                              prior_elements=['Csi', 'k', 'Rct'], subckt_name=subckt,
                              spectre=self.spectre or '// header\nsubckt %s (%s)\nends %s\n' % (
                                  subckt, ' '.join('SUB' if t == 'SUB' else 'n_' + t for t in terminals), subckt))
        if self.schema is not KEEP:
            out['schema'] = self.schema
            if self.schema is None:
                del out['schema']
        out['fit_error'] = dict(L_max=0.01, Q_max=0.02, gate_passed=self.status == 'ok')
        if self.status != 'ok':
            out['status'] = self.status
            out['reasons'] = ['network vs quick curves: L max 3 %']
        return out


def _with_fmp(netmodel):
    api = type('Api', (), {'PackError': PackError})
    return mock.patch.object(flux_quick, '_import_netmodel', return_value=(netmodel, api, Path('/fmp'), 'test'))


class QuickModelTests(unittest.TestCase):
    def test_fmp_unavailable_never_raises(self):
        with mock.patch.object(flux_quick, '_import_netmodel', side_effect=flux_quick.FmpUnavailable('no fmp')):
            out = flux_api.quick_model({'model': 'differential_inductor'}, f0_hz=1e10)
        self.assertEqual(out['status'], 'fmp_unavailable')
        self.assertEqual(out['schema'], 'flux.quick_model.v1')
        self.assertRegex(out['design_sha256'], r'^[0-9a-f]{64}$')
        with _with_fmp(FakeNetmodel(raises=PackError('pack sha mismatch'))):
            out = flux_api.quick_model({'model': 'differential_inductor'}, f0_hz=1e10)
        self.assertEqual(out['status'], 'fmp_unavailable')
        self.assertIn('pack sha mismatch', out['reasons'][0])
        with _with_fmp(FakeNetmodel(raises=ZeroDivisionError('boom'))):
            out = flux_api.quick_model({'model': 'differential_inductor'}, f0_hz=1e10)
        self.assertEqual(out['status'], 'invalid_input')
        bad = flux_api.quick_model({'model': 'differential_inductor', 'layers': 1})
        self.assertEqual(bad['status'], 'invalid_input')
        self.assertEqual(flux_api.quick_model({'model': 'nope'})['status'], 'invalid_input')

    def test_inductor_realized_design_digest_and_network(self):
        fmp = FakeNetmodel()
        design = {'model': 'differential_inductor', 'parameters': {'center_tap': True, 'width': '9'},
                  'layers': {'body': 'M9'}}
        with _with_fmp(fmp):
            out = flux_api.quick_model(design, f_hz=[1e9, 5e9], f0_hz=1.055e10, legs={'length_um': 130},
                                       name='fmpq_L_TANK')
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(out['schema'], 'flux.quick_model.v1')
        self.assertEqual(out['fmp_schema'], 'fmp.quick_model.v1')
        self.assertEqual(out['design_sha256'], flux_api.design_digest(design))
        self.assertEqual(out['params_sha256'], 'p' * 64)
        self.assertEqual(out['network']['terminals'], ['P', 'N', 'CT', 'SUB'])
        self.assertEqual(out['prior_elements'], ['Csi', 'k', 'Rct'])
        self.assertEqual(out['uncertainty_p90'], {'L_p90': 0.03, 'Q_p90': 0.126})
        self.assertEqual(out['fmp']['path'], '/fmp')
        call = fmp.calls[0]
        # realized, typed; the blank PGS / ring sizes are the numbers they stand for (coil edge + 10 / + 30 um)
        self.assertEqual(call['params'], dict(flux_api.canonical_design(design)['parameters'], pgs_extent=86.0, ring_extent=106.0))
        self.assertEqual(call['params']['width'], 9.0)
        self.assertEqual((call['f0'], call['name'], call['layers']), (1.055e10, 'fmpq_L_TANK', {'body': 'M9'}))
        self.assertEqual(call['legs']['length'], 130.0)
        self.assertIsNone(call['sense'])
        self.assertTrue(out['legs_used']['P']['estimated'])
        with _with_fmp(FakeNetmodel()):
            plain = flux_api.quick_model(design, f0_hz=1e10, elements=False)
        self.assertIsNone(plain['network'])

    def test_warnings_of_the_fitter_are_kept(self):
        class Warns(FakeNetmodel):
            def model(self, *args, **kwargs):
                note = dict(part='pgs', code='pgs_cover_clamped', fields=['pgs_extent'], message='evaluated at the limit')
                return dict(FakeNetmodel.model(self, *args, **kwargs), warnings=[note])
        with _with_fmp(Warns()):
            out = flux_api.quick_model({'model': 'differential_inductor'}, f0_hz=1e10)
        self.assertEqual(out['status'], 'ok')
        self.assertIn('pgs_cover_clamped', [w['code'] for w in out['warnings']])

    def test_fit_gate_failed_keeps_the_network(self):
        with _with_fmp(FakeNetmodel(status='fit_gate_failed')):
            out = flux_api.quick_model({'model': 'differential_inductor'}, f0_hz=1e10)
        self.assertEqual(out['status'], 'fit_gate_failed')
        self.assertIsNotNone(out['network'])

    def test_network_port_check(self):
        good = {'terminals': ['P1', 'P2', 'S1', 'S2', 'PCT', 'SUB'],
                'spectre': 'subckt q (n_P1 n_P2 n_S1 n_S2 n_PCT SUB)\nends q\n', 'subckt_name': 'q'}
        self.assertEqual(flux_quick.check_network(good, 'transformer', ['PCT']), [])
        self.assertTrue(flux_quick.check_network(good, 'transformer', []))             # PCT not on
        shuffled = dict(good, terminals=['SUB', 'P2', 'P1', 'S1', 'S2', 'PCT'])
        self.assertTrue(flux_quick.check_network(shuffled, 'transformer', ['PCT']))
        text = dict(good, spectre='subckt q (n_P2 n_P1 n_S1 n_S2 n_PCT SUB)\nends q\n')
        self.assertTrue(flux_quick.check_network(text, 'transformer', ['PCT']))

    def test_fmp_discovery_order(self):
        with tempfile.TemporaryDirectory(prefix='flux_fmp_') as tmp:
            def checkout(name, netmodel=True):
                root = Path(tmp) / name
                (root / 'modelpack' / 'quick').mkdir(parents=True)
                (root / 'modelpack' / 'quick' / 'api.py').write_text('')
                if netmodel:
                    (root / 'modelpack' / 'quick' / 'netmodel.py').write_text('')
                return root
            env, conf, old = checkout('env'), checkout('conf'), checkout('old', netmodel=False)
            config = Path(tmp) / 'flux_config.sh'
            config.write_text("# local\nexport FLUX_FMP_ROOT='%s'  # fmp\n" % conf)
            clean = {k: v for k, v in os.environ.items() if k not in ('FLUX_FMP_ROOT', 'FMP_ROOT')}
            with mock.patch.dict(os.environ, dict(clean, FLUX_FMP_ROOT=str(env)), clear=True):
                self.assertEqual(flux_quick.fmp_root(config), (env.resolve(), 'FLUX_FMP_ROOT'))
            with mock.patch.dict(os.environ, clean, clear=True):
                self.assertEqual(flux_quick.fmp_root(config), (conf.resolve(), 'flux_config.sh'))
            # an explicitly named checkout without netmodel is not silently replaced by another one
            with mock.patch.dict(os.environ, dict(clean, FLUX_FMP_ROOT=str(old)), clear=True):
                self.assertEqual(flux_quick.fmp_root(config), (None, 'FLUX_FMP_ROOT'))
            relative = Path(tmp) / 'rel.sh'
            relative.write_text('FLUX_FMP_ROOT=conf\n')
            self.assertEqual(flux_quick._config_value('FLUX_FMP_ROOT', relative), Path(tmp) / 'conf')

    def test_real_fmp_when_present(self):
        root, how = flux_quick.fmp_root()
        if root is None:
            self.skipTest('no model fitter checkout with quick.netmodel')
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest('numpy not available')
        design = {'model': 'differential_inductor', 'parameters': {'turns': 2, 'inner_diameter': 150,
                                                                  'center_tap': True, 'pgs_enabled': False,
                                                                  'ring_enabled': False}}
        out = flux_api.quick_model(design, f0_hz=1e10, legs={'length_um': 130})
        self.assertIn(out['status'], ('ok', 'fit_gate_failed', 'out_of_domain'), out.get('reasons'))
        self.assertEqual(out['design_sha256'], flux_api.design_digest(design))
        self.assertEqual(out['fmp']['found_by'], how)
        if out['network']:
            self.assertEqual(out['network']['terminals'], ['P', 'N', 'CT', 'SUB'])
            self.assertIn('Rct', out['prior_elements'])
        # another checkout's modelpack already imported (passive_tune's FMP_ROOT): this one still loads, apart
        import types
        decoy = types.ModuleType('modelpack')
        decoy.__file__ = '/elsewhere/modelpack/__init__.py'
        with mock.patch.dict(sys.modules, {'modelpack': decoy}):
            netmodel, api = flux_quick._load(root)
        self.assertEqual(Path(netmodel.__file__).resolve().parents[2], root)
        self.assertTrue(hasattr(api, 'PackError'))
        missing = flux_api.quick_model({'model': 'differential_inductor', 'parameters': {}}, f0_hz=1e10)
        self.assertIn(missing['status'], ('ok', 'fit_gate_failed', 'out_of_domain'))


# ---------------------------------------------------------------------------------------------------------------------
# Group 2: ds.flux_handoff.v1 (F2), app.py --design (F1), switch without an interface (F5), EMX port contract (F.3)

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
                self.assertEqual(record[key], value)              # DS fields unchanged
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


# ---------------------------------------------------------------------------------------------------------------------
# Further cases

FAKE_FMP = {
    'modelpack/__init__.py': '',
    'modelpack/quick/__init__.py': '',
    'modelpack/quick/api.py': 'import os\nROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))\n'
                              'class PackError(RuntimeError):\n    pass\n',
    'modelpack/quick/netmodel.py': 'from . import api\nROOT = api.ROOT\n',
    'modelpack/quick/tune.py': 'from . import api\nROOT = api.ROOT\n',
    'modelpack/quick/bias.py': '',
}

ORDER_CHILD = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
import flux_quick, passive_tune
order = sys.argv[2]
path_before = list(sys.path)
out = {}
def quick():
    netmodel, api, root, how = flux_quick._import_netmodel()
    out['quick'] = netmodel.ROOT
def tune():
    t, b, api = passive_tune._fmp()
    out['tune'] = t.ROOT
    out['tune_api'] = api.ROOT
for step in order.split(','):
    {'quick': quick, 'tune': tune}[step]()
out['public_modelpack'] = getattr(sys.modules.get('modelpack'), '__file__', None)
out['quick_on_path'] = os.environ['FLUX_FMP_ROOT'] in sys.path
print(json.dumps(out))
'''


class ReviewTests(unittest.TestCase):
    def test_quick_and_tune_use_one_checkout_in_both_orders(self):
        """one resolver (FLUX_FMP_ROOT, FMP_ROOT, flux_config.sh, siblings, PATH) for quick_model and
        passive_tune; quick_model still loads privately, so it never becomes the public package."""
        import subprocess
        with tempfile.TemporaryDirectory(prefix='flux_fmp_order_') as tmp:
            roots = {}
            for name in ('quick_fmp', 'tune_fmp'):
                for rel, text in FAKE_FMP.items():
                    target = Path(tmp) / name / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text)
                roots[name] = str((Path(tmp) / name).resolve())
            env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH',)}
            env.update(FLUX_FMP_ROOT=roots['quick_fmp'], FMP_ROOT=roots['tune_fmp'], PYTHONDONTWRITEBYTECODE='1')
            for order in ('quick,tune', 'tune,quick', 'quick,tune,quick,tune', 'quick'):
                done = subprocess.run([sys.executable, '-c', ORDER_CHILD, str(ROOT), order], env=env, cwd=tmp,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
                self.assertEqual(done.returncode, 0, done.stderr.decode())
                out = json.loads(done.stdout.decode().strip().splitlines()[-1])
                self.assertEqual(out['quick'], roots['quick_fmp'], order)          # FLUX_FMP_ROOT wins for both
                if 'tune' in order:
                    self.assertEqual(out['tune'], roots['quick_fmp'], order)
                    self.assertEqual(out['tune_api'], roots['quick_fmp'], order)
                    self.assertTrue(out['public_modelpack'].startswith(roots['quick_fmp']), order)
                else:
                    self.assertIsNone(out['public_modelpack'], order)              # quick alone: nothing public
                    self.assertFalse(out['quick_on_path'], order)

    def test_frozen_inputs_strict_and_handoff_exempt_by_name(self):
        """P1-2: a frozen entry without path / sha256 stops the job; ds_handoff is a record even with a path."""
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
        """P2-2: design.leg_pins survives the hand-off import, is in the digest and in changed_keys."""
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
        self.assertEqual(ds_handoff.changed_keys(applied, dict(applied, model='octagonal_inductor')), ['model'])
        self.assertEqual(ds_handoff.import_report({'model': 'differential_inductor', 'parameters': {},
                                                   'leg_pins': pins}, set(), set(), {}, {'parameters': {}})['dropped'],
                         ['leg_pins'])

    def test_digest_and_quick_share_number_normalization_with_real_fmp(self):
        """P2-3: equal digests give equal fmp inputs and statuses (the real fitter, M1)."""
        root = ROOT.parent / flux_quick.MAIN_REPO
        if not (root / 'modelpack' / 'quick' / 'netmodel.py').is_file():
            self.skipTest('no model fitter checkout with quick.netmodel')
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest('numpy not available')
        base = {'model': 'differential_inductor', 'parameters': {'turns': 2, 'inner_diameter': 150, 'width': 8,
                                                                  'pgs_enabled': False, 'ring_enabled': False}}
        results = []
        with mock.patch.dict(os.environ, {'FLUX_FMP_ROOT': str(root)}):
            for change in ({}, {'width': '8'}, {'width': '8.0'}, {'turns': '2'}, {'inner_diameter': '150'}):
                design = copy.deepcopy(base)
                design['parameters'].update(change)
                out = flux_api.quick_model(design, f0_hz=1e10, legs={'length_um': 130})
                self.assertEqual(out['fmp']['path'], str(root.resolve()))
                results.append((out['design_sha256'], out['status'], out.get('params_sha256'),
                                (out.get('at_f0') or {}).get('L_h')))
        self.assertEqual(len(set(results)), 1, results)
        self.assertIn(results[0][1], ('ok', 'fit_gate_failed'))
        bad = copy.deepcopy(base)
        bad['parameters']['width'] = 'oops'
        self.assertEqual(flux_api.quick_model(bad, f0_hz=1e10)['status'], 'invalid_input')

    def test_generation_failure_and_bad_leg_lengths(self):
        """P2-4: with a PDK a design that does not generate is an error, never an estimated 'ok'; lengths >= 0."""
        tech = str(ROOT / 'tests' / 'fixtures' / 'generic_d.json')
        design = {'model': 'differential_inductor', 'parameters': {'pgs_enabled': False, 'ring_enabled': False},
                  'layers': {'body': 'M9', 'crossing': 'M9'}}
        with _with_fmp(FakeNetmodel()):
            out = flux_api.quick_model(design, technology=tech, f0_hz=1e10, legs={'length_um': 50})
            self.assertEqual(out['status'], 'invalid_input')
            self.assertIn('same_underpass_layer', [e.get('code') for e in out['errors']])
            good = dict(design, layers={'body': 'M9', 'crossing': 'M8'})
            self.assertEqual(flux_api.quick_model(good, technology=tech, f0_hz=1e10,
                                                  legs={'length_um': 50})['status'], 'ok')
            for legs in ({'length_um': -50}, {'length_um': float('nan')}, {'length_um': 'x'}, {'P': {'length_um': 5}},
                         {'Q': {'length_um': 5}, 'length_um': 5}, [130]):
                out = flux_api.quick_model(good, f0_hz=1e10, legs=legs)
                self.assertEqual(out['status'], 'invalid_input', legs)
            ok = flux_api.quick_model(good, f0_hz=1e10, legs={'P': {'length_um': 0}, 'length_um': 20})
            self.assertEqual(ok['status'], 'ok')
            self.assertEqual((ok['legs_used']['P']['length_um'], ok['legs_used']['N']['length_um']), (0.0, 20.0))

    def test_unrecognized_fmp_responses_are_refused(self):
        """P2-5: an unknown schema, a missing schema, reordered terminals or a subckt that disagrees: refused."""
        design = {'model': 'differential_inductor', 'parameters': {'center_tap': True}}
        for fmp, why in ((FakeNetmodel(keep_schema=False, schema='fmp.quick_model.v2'), 'schema'),
                         (FakeNetmodel(keep_schema=False, schema=None), 'schema'),
                         (FakeNetmodel(terminals=['N', 'P', 'CT', 'SUB']), 'ports'),
                         (FakeNetmodel(spectre='subckt fmpq_dind (n_N n_P n_CT SUB)\nends fmpq_dind\n'), 'ports')):
            with _with_fmp(fmp):
                out = flux_api.quick_model(design, f0_hz=1e10)
            self.assertEqual(out['status'], 'fmp_unavailable', why)
            self.assertIsNone(out.get('network'))
        with _with_fmp(FakeNetmodel()):
            self.assertEqual(flux_api.quick_model(design, f0_hz=1e10)['status'], 'ok')

    def test_real_fmp_network_text_matches_terminals(self):
        root = ROOT.parent / flux_quick.MAIN_REPO
        if not (root / 'modelpack' / 'quick' / 'netmodel.py').is_file():
            self.skipTest('no model fitter checkout with quick.netmodel')
        with mock.patch.dict(os.environ, {'FLUX_FMP_ROOT': str(root)}):
            for design, expected in (
                    ({'model': 'differential_inductor', 'parameters': {'turns': 2, 'inner_diameter': 150,
                                                                       'center_tap': True, 'pgs_enabled': False,
                                                                       'ring_enabled': False}}, 'P N CT SUB'),
                    ({'model': 'coplanar_transformer', 'parameters': {'spacing': 4, 'primary_center_tap': True,
                                                                      'pgs_enabled': False, 'ring_enabled': False}},
                     'P1 P2 S1 S2 PCT SUB')):
                if design['model'] not in {row['id'] for row in flux_api.catalog()['structures']}:
                    continue            # its pack is not installed
                out = flux_api.quick_model(design, f0_hz=1e10)
                self.assertIn(out['status'], ('ok', 'fit_gate_failed'), out['reasons'])
                self.assertEqual(' '.join(out['network']['terminals']), expected)
                if out['network'].get('spectre'):
                    import re
                    declared = re.search(r'^\s*subckt\s+\S+\s*\(([^)]*)\)', out['network']['spectre'], re.M).group(1)
                    self.assertEqual(' '.join(d[2:] if d.startswith('n_') else d for d in declared.split()), expected)

class MutatedNetmodel(FakeNetmodel):
    def __init__(self, mutate, **kw):
        FakeNetmodel.__init__(self, **kw)
        self.mutate = mutate

    def model(self, *args, **kwargs):
        out = FakeNetmodel.model(self, *args, **kwargs)
        self.mutate(out)
        return out


class ReviewFollowUpTests(unittest.TestCase):
    TECH = str(ROOT / 'tests' / 'fixtures' / 'generic_d.json')
    BASE = {'model': 'differential_inductor', 'parameters': {'turns': 2, 'inner_diameter': 150, 'width': 8,
                                                             'pgs_enabled': False, 'ring_enabled': False},
            'layers': {'body': 'M9', 'crossing': 'M8'}}

    def test_pdk_generates_even_without_legs(self):
        """#3: with a technology the design must generate, legs given or not."""
        bad = dict(self.BASE, layers={'body': 'M9', 'crossing': 'M9'})
        fmp = FakeNetmodel()
        with _with_fmp(fmp):
            out = flux_api.quick_model(bad, technology=self.TECH, f0_hz=1e10)
            self.assertEqual(out['status'], 'invalid_input')
            self.assertIn('same_underpass_layer', [e.get('code') for e in out['errors']])
            self.assertEqual(fmp.calls, [])
            self.assertEqual(flux_api.quick_model(self.BASE, technology=self.TECH, f0_hz=1e10)['status'], 'ok')
            self.assertEqual(flux_api.quick_model(bad, f0_hz=1e10)['status'], 'ok')    # no PDK: not checked

    def test_custom_main_pin_stands_for_its_leg(self):
        design = dict(self.BASE, leg_pins={'L1': [{'name': 'ALT', 'ratio': 0.4, 'length': 1.0}]})
        with _with_fmp(FakeNetmodel()):
            out = flux_api.quick_model(design, technology=self.TECH, f0_hz=1e10, legs={'length_um': 50})
            plain = flux_api.quick_model(self.BASE, technology=self.TECH, f0_hz=1e10, legs={'length_um': 50})
        self.assertEqual(out['status'], 'ok', out['reasons'])
        self.assertEqual(out['legs_spec'], plain['legs_spec'])

    def test_ok_needs_a_well_formed_network_of_the_requested_class(self):
        """#4: status ok without network / subckt, a non-object network or another class: refused."""
        design = {'model': 'differential_inductor', 'parameters': {'center_tap': True}}
        cases = [
            (lambda r: r.update(network=None), 'fmp_unavailable'),
            (lambda r: r.pop('network'), 'fmp_unavailable'),
            (lambda r: r['network'].update(spectre=None), 'fmp_unavailable'),
            (lambda r: r['network'].update(spectre='// no declaration\nends x\n'), 'fmp_unavailable'),
            (lambda r: r.update(network=[1, 2]), 'fmp_unavailable'),
            (lambda r: r.update(**{'class': 'transformer'}), 'fmp_unavailable'),
            (lambda r: r['network'].update(terminals=['P1', 'P2', 'S1', 'S2', 'SUB'],
                                           spectre='subckt x (n_P1 n_P2 n_S1 n_S2 SUB)\nends x\n'),
             'fmp_unavailable'),
            (lambda r: None, 'ok'),
        ]
        for mutate, expected in cases:
            with _with_fmp(MutatedNetmodel(mutate)):
                out = flux_api.quick_model(design, f0_hz=1e10)
            self.assertEqual(out['status'], expected, out.get('reasons'))
        # a gate-failed model may come without a netlist (fmp marks it): still delivered
        with _with_fmp(MutatedNetmodel(lambda r: r['network'].update(spectre=None), status='fit_gate_failed')):
            self.assertEqual(flux_api.quick_model(design, f0_hz=1e10)['status'], 'fit_gate_failed')

    def test_numbers_read_like_the_digest(self):
        """#5: '50' legs == 50; leg_pins ratio -0.0 == 0.0; integers beyond float give ValueError, not
        OverflowError."""
        import ds_handoff
        with _with_fmp(FakeNetmodel()):
            a = flux_api.quick_model(self.BASE, f0_hz=1e10, legs={'length_um': 50})
            b = flux_api.quick_model(self.BASE, f0_hz=1e10, legs={'length_um': '50'})
            c = flux_api.quick_model(self.BASE, f0_hz=1e10, legs={'P': {'length_um': '50.0'}, 'length_um': 50})
        self.assertEqual((a['status'], a['legs_spec']), (b['status'], b['legs_spec']))
        self.assertEqual(a['legs_spec'], c['legs_spec'])
        zero = [flux_api.design_digest(dict(self.BASE, leg_pins={'L1': [{'name': 'ALT', 'ratio': r, 'length': 1.0}]}))
                for r in (-0.0, 0.0)]
        self.assertEqual(zero[0], zero[1])
        huge = dict(self.BASE, parameters=dict(self.BASE['parameters'], width=10 ** 400))
        with self.assertRaises(ValueError):
            flux_api.design_digest(huge)
        record = ds_handoff.record({'id': 'u'}, self.BASE, huge)
        self.assertIsNone(record['flux_design_sha256'])
        self.assertTrue(record['modified'])
        with _with_fmp(FakeNetmodel()):
            self.assertEqual(flux_api.quick_model(huge, f0_hz=1e10)['status'], 'invalid_input')
