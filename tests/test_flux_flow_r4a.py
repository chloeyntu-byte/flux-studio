"""R4a fixes: quick / full selection verdict, flow artifacts (cells, nport_checks, inductance_checks), tune and registry CLI."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
import flux_flow
import nport_checks
import passive_top
import passive_tune
import test_interface_v1 as ti
from test_flux_flow import Work, fake_native, run_cli, NATIVE, TECH_FILE


def quick_receipt(status='completed', trust='trusted'):
    receipt = dict(selected=None, status=status, quick=True, attempts=[dict(tier='S0', status=trust)])
    if status == 'completed':
        receipt.update(trust=trust, diagnostic_tier='S0')
    return receipt


class VerdictTests(unittest.TestCase):
    def test_schemas(self):
        v = flux_flow.selection_verdict
        # quick: status completed + trust
        self.assertEqual(v(quick_receipt(), True), (True, None))
        ok, why = v(quick_receipt(trust='untrusted'), True)
        self.assertFalse(ok)
        self.assertIn('untrusted', why)
        self.assertFalse(v(quick_receipt(trust='unverified (no companion)'), True)[0])
        ok, why = v(dict(status='error', attempts=[dict(error='boom')]), True)
        self.assertFalse(ok)
        self.assertIn('boom', why)
        self.assertFalse(v(dict(status='completed'), True)[0])
        # full: status trusted
        self.assertEqual(v(dict(selected='S3', status='trusted'), False), (True, None))
        self.assertFalse(v(dict(status='untrusted'), False)[0])
        # a quick-style receipt is not a trusted full selection and vice versa
        self.assertFalse(v(quick_receipt(), False)[0])
        self.assertFalse(v(dict(status='trusted'), True)[0])


def fake_solve(case, receipt, quick):
    def solve_emx(passive, em_cell, result, context, run_dir, band, f0, overrides, **kw):
        directory = Path(run_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'emx_selection.json').write_text(json.dumps(receipt))
        if receipt.get('status') == 'trusted':
            (directory / 'S3').mkdir()
            nport = ti.fake_nport(result, touchstone=str(directory / 'S3' / 'x.s7p'), frequencies_hz=[1e9],
                                  companion=dict(directory=str(directory / 'companion')))
            return nport, dict(receipt, attempts=[dict(inductance_checks=[dict(winding='p', l_nh=1.0)])])
        return None, receipt
    patcher = mock.patch.object(passive_top, 'solve_emx', solve_emx)
    patcher.start()
    case.addCleanup(patcher.stop)


class QuickFlowTests(Work):
    def run_flow(self, receipt, quick):
        fake_native(self)
        fake_solve(self, receipt, quick)
        path, _ = self.write_interface()
        data = dict(schema='flux.flow.profile.v1', interface=str(path), out_dir=str(self.dir / 'run'), native=NATIVE,
                    emx=dict(mode='solve', quick=quick, capacity=False))
        profile = self.dir / 'profile.json'
        profile.write_text(json.dumps(data))
        code, text = run_cli('flow', '--profile', str(profile), '--json')
        return code, json.loads(text)

    def test_quick_trusted_is_ok(self):
        code, result = self.run_flow(quick_receipt(), True)
        self.assertEqual((code, result['status']), (0, 'done'), result['errors'])
        self.assertFalse(result['trusted'])      # quick never claims a trusted EM record
        self.assertEqual(result['artifacts']['em_cell']['cell'].endswith('_EM'), True)

    def test_quick_untrusted_exit_1_with_reason(self):
        for receipt in (quick_receipt(trust='untrusted'), dict(status='error', quick=True, attempts=[dict(error='no companion')])):
            code, result = self.run_flow(receipt, True)
            self.assertEqual((code, result['status']), (1, 'failed'))
            self.assertEqual(result['errors'][0]['code'], 'emx_untrusted')
            self.assertIn('Quick EMX is not trusted (', result['errors'][0]['message'])

    def test_full_trusted_and_untrusted(self):
        code, result = self.run_flow(dict(selected='S3', status='trusted', attempts=[]), False)
        self.assertEqual((code, result['status'], result['trusted']), (0, 'done', True), result['errors'])
        code, result = self.run_flow(dict(selected=None, status='untrusted', attempts=[]), False)
        self.assertEqual((code, result['errors'][0]['code']), (1, 'emx_untrusted'))
        self.assertIn("selection status is 'untrusted'", result['errors'][0]['message'])

    def test_artifacts(self):
        fake_native(self)

        def run_pairs(directory, frequencies, spectre=True, out=None, **kw):
            Path(out).mkdir(parents=True, exist_ok=True)
            (Path(out) / 'nport_checks.json').write_text('{}')
            return dict(trusted=True, errors=[], trust='trusted')
        patcher = mock.patch.object(nport_checks, 'run_pairs', run_pairs)
        patcher.start()
        self.addCleanup(patcher.stop)
        path, _ = self.write_interface()
        profile = self.dir / 'p.json'
        profile.write_text(json.dumps(dict(interface=str(path), out_dir=str(self.dir / 'run'), native=NATIVE,
                                           emx=dict(mode='solve', capacity=False))))
        code, text = run_cli('flow', '--profile', str(profile), '--json')
        self.assertEqual(code, 0, text)
        art = json.loads(text)['artifacts']
        self.assertEqual((art['passive_cell']['library'], art['passive_cell']['view']), ('LIB', 'layout'))
        self.assertEqual(art['em_cell']['cell'], art['passive_cell']['cell'] + '_EM')
        for key in ('nport_checks', 'inductance_checks'):
            self.assertTrue(Path(art[key]).is_file(), key)
        self.assertEqual(json.loads(Path(art['inductance_checks']).read_text()), [])
        status = json.loads((self.dir / 'run' / 'status.json').read_text())
        for key in ('passive_cell', 'em_cell', 'nport_checks', 'inductance_checks'):
            self.assertEqual(status['outputs'][key], art[key])

    def test_missing_files_not_listed(self):
        fake_native(self)                          # run_pairs writes nothing: no nport_checks.json
        path, _ = self.write_interface()
        profile = self.dir / 'p.json'
        profile.write_text(json.dumps(dict(interface=str(path), out_dir=str(self.dir / 'run'), native=NATIVE,
                                           emx=dict(mode='solve', capacity=False))))
        art = json.loads(run_cli('flow', '--profile', str(profile), '--json')[1])['artifacts']
        self.assertNotIn('nport_checks', art)
        draw = self.dir / 'd.json'
        draw.write_text(json.dumps(dict(interface=str(path), out_dir=str(self.dir / 'run2'), technology=str(TECH_FILE),
                                        emx=dict(mode='none'))))
        art = json.loads(run_cli('flow', '--profile', str(draw), '--json')[1])['artifacts']
        for key in ('passive_cell', 'em_cell', 'nport_checks', 'inductance_checks'):
            self.assertNotIn(key, art)


class TuneCliTests(Work):
    def request(self, **extra):
        path, iface = self.write_interface()
        data = dict(iface=str(path), magnet=iface['passive']['magnets'][0]['name'], technology=None)
        data.update(extra)
        req = self.dir / 'req.json'
        req.write_text(json.dumps(data))
        return req

    def test_ok_writes_output(self):
        seen = {}

        def fake_tune(iface, magnet, technology, **kw):
            seen.update(magnet=magnet, kw=kw, has_iface=isinstance(iface, dict))
            return dict(schema=passive_tune.TUNE_SCHEMA, ok=True, errors=[], warnings=[], selected=dict(structure='x'))
        with mock.patch.object(passive_tune, 'tune', fake_tune):
            req = self.request(tolerance=0.2, top_k=3)
            out = self.dir / 'sub' / 'out.json'
            code, text = run_cli('tune', '--request', str(req), '--out', str(out), '--json')
        self.assertEqual(code, 0, text)
        self.assertTrue(seen['has_iface'])
        self.assertEqual((seen['kw']['tolerance'], seen['kw']['top_k']), (0.2, 3))
        self.assertTrue(json.loads(out.read_text())['ok'])

    def test_exit_codes(self):
        out = self.dir / 'out.json'
        req = self.request()
        # fmp missing: 2
        with mock.patch.object(passive_tune, '_fmp', mock.Mock(side_effect=ImportError('no fmp'))):
            code, _ = run_cli('tune', '--request', str(req), '--out', str(out))
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.read_text())['errors'][0]['code'], 'fmp_unavailable')
        # tune fails: 1
        with mock.patch.object(passive_tune, 'tune', side_effect=RuntimeError('bad')):
            code, _ = run_cli('tune', '--request', str(req), '--out', str(out))
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.read_text())['errors'][0]['code'], 'tune_failed')
        # tune result not ok with tune_input: 2
        with mock.patch.object(passive_tune, 'tune', return_value=dict(ok=False, warnings=[], errors=[dict(code='tune_input', message='m')])):
            self.assertEqual(run_cli('tune', '--request', str(req), '--out', str(out))[0], 2)
        # bad request: unreadable, unknown field, missing magnet: 2
        self.assertEqual(run_cli('tune', '--request', str(self.dir / 'nope.json'), '--out', str(out))[0], 2)
        for bad in (dict(bogus=1), dict(magnet='')):
            req = self.request(**bad)
            code, _ = run_cli('tune', '--request', str(req), '--out', str(out))
            self.assertEqual(code, 2, bad)
            self.assertEqual(json.loads(out.read_text())['errors'][0]['code'], 'invalid_input')
        self.assertEqual(run_cli('tune', '--out', str(out), '--json')[0], 2)


class RegistryCliTests(Work):
    def test_registry_and_space(self):
        code, text = run_cli('registry', '--json')
        self.assertEqual(code, 0)
        data = json.loads(text)
        self.assertEqual(data['schema'], flux_api.passive_registry()['schema'])
        self.assertTrue(data['structures'])
        cls = data['structures'][0]['class']
        code, text = run_cli('registry', '--json', '--space', cls)
        self.assertEqual(code, 0, text)
        self.assertEqual(json.loads(text)['schema'], flux_api.passive_space(cls)['schema'])
        code, text = run_cli('registry', '--json', '--space', 'no_such_class')
        self.assertEqual((code, json.loads(text)['ok']), (2, False))
        self.assertEqual(run_cli('registry', '--json', '--technology', str(self.dir / 'absent.json'))[0], 2)
        self.assertEqual(run_cli('registry', '--json', '--technology', str(TECH_FILE))[0], 0)

    def test_describe_lists_commands(self):
        commands = json.loads(run_cli('describe', '--json')[1])['commands']
        self.assertIn('--request', commands['tune']['usage'])
        self.assertIn('registry', commands)


if __name__ == '__main__':
    unittest.main()
