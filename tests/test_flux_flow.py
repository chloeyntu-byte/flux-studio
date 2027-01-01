"""Passive_TOP public API (passive_top_build / passive_top_emx / em_status), flow profile, describe, status.json,
exit codes and the command wrapper hook (tool contract v1.5).  No Virtuoso, EMX or license: the native steps are
replaced at the Flux seams (open_native, write_oa, export_gds, write_em_cell, solve_emx, nport_checks.run_pairs) and
the command hook is tested on the real run_skill / _run_stage entries with fake executables."""
import argparse
import contextlib
import copy
import io
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import cadence
import command_hook
import em_solver
import emx_adapter
import flux_api
import flux_cli
import flux_flow
import interface_v1
import nport_checks
import passive_top
import test_interface_v1 as ti

TECH_FILE = ROOT / 'tests' / 'fixtures' / 'generic_d.json'
TECH = ti.TECH
BASE = Path(os.environ.get('FLUX_TEST_TMP') or Path(tempfile.gettempdir()) / 'flux-pubapi-tmp')


class Work(unittest.TestCase):
    def setUp(self):
        BASE.mkdir(parents=True, exist_ok=True)
        self.dir = Path(tempfile.mkdtemp(prefix='flowtest_', dir=str(BASE)))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        saved = os.environ.pop(command_hook.ENV, None)
        self.addCleanup(lambda: os.environ.__setitem__(command_hook.ENV, saved) if saved is not None else None)
        previous = command_hook.configure(None)
        self.addCleanup(command_hook.configure, previous)

    def write_interface(self, name='interface.json', **edits):
        iface = ti.interface()
        iface['passive']['em_spec'] = dict(f_min_hz=5e8, f0_hz=1e9, f_max_hz=2e9, harmonics=3)
        iface.update(edits)
        path = self.dir / name
        path.write_text(json.dumps(iface))
        return path, iface


def fake_native(case):
    """Replace the native seams: library open, OA write, GDS export, EM cell, EMX solve and the nport checks."""
    calls = []

    def open_native(native, out_dir):
        calls.append('open_native')
        return TECH

    def capture(design, expected_library=None):
        calls.append('capture')
        return dict(schema='flux.emx.source.v1', runtime={}, identity={})

    def write_oa(result, library, context, cell=None, annotate=True):
        calls.append('write_oa')
        return dict(cell=cell or result.get('cell'), geometry_hash=result['oa_geometry_sha256'], library=library, run_dir=str(case.dir))

    def export_gds(library, cell, geometry, context, run_dir, passive=None, overrides=None):
        calls.append('export_gds')
        if overrides:
            calls.append(('gds options', overrides))
        path = Path(run_dir)
        path.mkdir(parents=True, exist_ok=True)
        (path / 'passive.gds').write_bytes(b'gds')
        return path / 'passive.gds', dict(warnings=[])

    def write_em_cell(result, library, context, passive, cell=None):
        calls.append('write_em_cell')
        return dict(cell=passive['cell'] + '_EM', passive_cell=passive['cell'], em_hash='x', run_dir=str(case.dir))

    def solve_emx(passive, em_cell, result, context, run_dir, band, f0, overrides, **kw):
        calls.append('solve_emx')
        directory = Path(run_dir)
        (directory / 'S3').mkdir(parents=True)
        nport = ti.fake_nport(result, touchstone=str(directory / 'S3' / 'x.s7p'), frequencies_hz=[1e9],
                              companion=dict(directory=str(directory / 'companion')))
        if kw.get('before_solve'):
            kw['before_solve']()
        receipt = dict(selected='S3', status='trusted', attempts=[dict(inductance_checks=[])])
        (directory / 'emx_selection.json').write_text(json.dumps(receipt))
        return nport, receipt

    def run_pairs(directory, frequencies, spectre=True, out=None, **kw):
        calls.append('run_pairs')
        calls.append(('band', list(frequencies)))
        return dict(trusted=True, errors=[], trust='trusted')

    patches = [mock.patch.object(flux_flow, 'open_native', open_native),
               mock.patch('backend.capture_generation_context', capture),
               mock.patch.object(passive_top, 'write_oa', write_oa),
               mock.patch.object(passive_top, 'export_gds', export_gds),
               mock.patch.object(passive_top, 'write_em_cell', write_em_cell),
               mock.patch.object(passive_top, 'solve_emx', solve_emx),
               mock.patch.object(nport_checks, 'run_pairs', run_pairs),
               mock.patch.object(nport_checks, 'spectre_problem', lambda: ''),
               mock.patch.object(flux_flow, 'wait_for_emx_capacity', lambda **kw: calls.append('capacity'))]
    for patcher in patches:
        patcher.start()
        case.addCleanup(patcher.stop)
    return calls


NATIVE = dict(workspace='/ws', library='LIB', create_library=False)


class BuildTests(Work):
    def test_offline_build_writes_assembly_and_geometry_interface(self):
        path, iface = self.write_interface()
        out = flux_api.passive_top_build(iface=str(path), technology=str(TECH_FILE), out_dir=str(self.dir / 'out'))
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual((out['status'], out['em_status'], out['trusted']), ('assembled', 'not_solved', False))
        self.assertIsNone(out['gds'])
        self.assertIn('oa_not_written', [w.get('code') for w in out['warnings']])
        written = json.loads(Path(out['interface']).read_text())
        self.assertEqual(flux_api.em_status(written)['status'], 'missing')
        self.assertTrue(Path(out['assembly']).is_file())
        self.assertEqual(len(out['em_dep_hash']), 64)
        self.assertNotIn('_session', flux_flow._public(out))

    def test_assembly_input_and_snapshot_technology(self):
        asm = interface_v1.assembly_from_interface(ti.interface())
        out = flux_api.passive_top_build(assembly=asm, technology=TECH, out_dir=str(self.dir / 'a'))
        self.assertTrue(out['ok'], out['errors'])
        self.assertNotIn('interface', out)          # no interface to write the passive section into

    def test_never_raises_and_structured_errors(self):
        cases = [dict(),                                                           # nothing given
                 dict(iface=ti.interface(), assembly={}, out_dir=str(self.dir)),   # both
                 dict(iface=str(self.dir / 'missing.json'), technology=TECH, out_dir=str(self.dir)),
                 dict(iface=ti.interface(), technology=str(self.dir / 'nope.json'), out_dir=str(self.dir)),
                 dict(iface=ti.interface(), out_dir=str(self.dir)),                # no technology, no native
                 dict(iface=ti.interface(), native={'library': 'X'}, out_dir=str(self.dir)),
                 dict(iface={'schema': 'other'}, technology=TECH, out_dir=str(self.dir))]
        for kwargs in cases:
            with self.subTest(kwargs=sorted(kwargs)):
                out = flux_api.passive_top_build(**kwargs)
                self.assertFalse(out['ok'])
                self.assertEqual(out['status'], 'failed')
                self.assertTrue(out['errors'])
                self.assertTrue({'code', 'message'} <= set(out['errors'][0]))
                self.assertIsInstance(out['warnings'], list)

    def test_assembly_error_is_reported(self):
        iface = ti.interface()
        iface['active']['legs'][0]['min_length_um'] = 500
        iface['active']['legs'][0]['min_width_um'] = 12
        out = flux_api.passive_top_build(iface=iface, technology=TECH, out_dir=str(self.dir))
        self.assertFalse(out['ok'])
        self.assertIn('assembly_min_leg_width', [e['code'] for e in out['errors']])

    def test_native_build_writes_oa_and_gds(self):
        calls = fake_native(self)
        out = flux_api.passive_top_build(iface=ti.interface(), native=NATIVE, out_dir=str(self.dir / 'n'))
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['status'], 'built')
        self.assertEqual(calls, ['open_native', 'capture', 'write_oa', 'export_gds'])
        self.assertTrue(out['gds'].endswith('passive.gds'))
        self.assertEqual(out['oa']['cell'], 'TOYVCO_PASSIVE')
        self.assertEqual(out['library'], 'LIB')

    def test_native_failure_is_an_error_not_an_exception(self):
        fake_native(self)
        with mock.patch.object(passive_top, 'write_oa', side_effect=ValueError('The Passive_TOP cell already exists')):
            out = flux_api.passive_top_build(iface=ti.interface(), native=NATIVE, out_dir=str(self.dir / 'n'))
        self.assertFalse(out['ok'])
        self.assertEqual(out['errors'][0]['code'], 'native_failed')
        self.assertEqual(out['stage'], 'oa')


class EmxTests(Work):
    def test_emx_with_fake_solver_gives_fresh_record(self):
        calls = fake_native(self)
        path, iface = self.write_interface()
        build = flux_api.passive_top_build(iface=str(path), native=NATIVE, out_dir=str(self.dir / 'o'))
        solved = flux_api.passive_top_emx(build=build, run_dir=str(self.dir / 'o' / 'emx'))
        self.assertTrue(solved['ok'], solved['errors'])
        self.assertEqual((solved['status'], solved['em_status'], solved['trusted']), ('trusted', 'fresh', True))
        self.assertEqual(solved['mode'], 'new-emx')
        self.assertIn('capacity', calls)
        self.assertIn(('band', [1.0]), calls)
        status = flux_api.em_status(solved['interface'])
        self.assertEqual((status['status'], status['fresh'], status['reasons']), ('fresh', True, []))
        self.assertEqual(status['interface_status'], interface_v1.em_status(json.loads(Path(solved['interface']).read_text())))
        self.assertEqual(status['em_dep']['stored'], status['em_dep']['present'])

    def test_emx_none_draws_only_and_untrusted_nport_checks_fail(self):
        fake_native(self)
        build = flux_api.passive_top_build(iface=ti.interface(), native=NATIVE, out_dir=str(self.dir / 'o'))
        drawn = flux_api.passive_top_emx(build=build, emx='none')
        self.assertTrue(drawn['ok'])
        self.assertEqual((drawn['status'], drawn['em_status'], drawn['trusted']), ('geometry_only', 'not_solved', False))
        self.assertEqual(flux_api.em_status(drawn['interface'])['status'], 'missing')
        spec = dict(f_min_hz=5e8, f0_hz=1e9, f_max_hz=2e9, harmonics=3)
        with mock.patch.object(nport_checks, 'run_pairs', return_value=dict(trusted=False, errors=[{'x': 1}])):
            bad = flux_api.passive_top_emx(build=build, run_dir=str(self.dir / 'o' / 'emx2'), em_spec=spec)
        self.assertFalse(bad['ok'])
        self.assertEqual((bad['status'], bad['errors'][0]['code']), ('untrusted', 'nport_checks_failed'))

    def test_emx_input_errors_never_raise(self):
        for kwargs in (dict(emx='maybe'), dict(), dict(build=dict(ok=False, errors=[], warnings=[]))):
            with self.subTest(kwargs=sorted(kwargs)):
                out = flux_api.passive_top_emx(**kwargs)
                self.assertFalse(out['ok'])
                self.assertTrue(out['errors'])
        # an offline build has no OA cell: EMX says so
        built = flux_api.passive_top_build(iface=ti.interface(), technology=TECH, out_dir=str(self.dir / 'x'))
        out = flux_api.passive_top_emx(build=built)
        self.assertEqual(out['errors'][0]['code'], 'native_unavailable')
        fake_native(self)
        native_build = flux_api.passive_top_build(iface=ti.interface(), native=NATIVE, out_dir=str(self.dir / 'y'))
        out = flux_api.passive_top_emx(build=native_build)                  # the interface has no em_spec
        self.assertEqual(out['errors'][0]['code'], 'invalid_input')


class EmStatusTests(Work):
    def solved(self):
        iface = ti.interface()
        result = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        base = interface_v1.write_passive(iface, result)
        nport = ti.fake_nport(result, touchstone='x.s7p', ports=[dict(name=n) for n in result['ports']['signals']])
        return interface_v1.write_passive(base, result, nport), base

    def test_three_states(self):
        fresh, missing = self.solved()
        got = flux_api.em_status(fresh)
        self.assertEqual((got['ok'], got['status'], got['fresh'], got['interface_status']), (True, 'fresh', True, 'current'))
        got = flux_api.em_status(missing)
        self.assertEqual((got['ok'], got['status'], got['fresh']), (True, 'missing', False))
        self.assertEqual(got['reasons'][0]['code'], 'no_em_record')
        stale = copy.deepcopy(fresh)
        stale['top_assembly']['gnd_ring']['width'] = 12
        got = flux_api.em_status(stale)
        self.assertEqual((got['status'], got['interface_status']), ('stale', 'stale'))
        self.assertIn('ring_changed', [r['code'] for r in got['reasons']])
        # a path works as well
        path = self.dir / 'f.json'
        path.write_text(json.dumps(fresh))
        self.assertEqual(flux_api.em_status(str(path))['status'], 'fresh')

    def test_reasons_for_other_stale_causes(self):
        fresh, _ = self.solved()
        moved = copy.deepcopy(fresh)
        moved['active']['connection_points'][0]['at'][0] += 1
        got = flux_api.em_status(moved)
        self.assertEqual(got['status'], 'stale')
        self.assertTrue(got['reasons'])
        self.assertNotEqual(got['em_dep']['stored'], got['em_dep']['present'])
        self.assertIn('em_dep_changed', [r['code'] for r in got['reasons']])
        spec = copy.deepcopy(fresh)
        del spec['passive']['em']['solver']
        got = flux_api.em_status(spec)
        self.assertEqual(got['status'], 'stale')
        self.assertIn('em_record_incomplete', [r['code'] for r in got['reasons']])

    def test_unreadable_interface(self):
        for bad in ({'schema': 'other'}, str(self.dir / 'missing.json'), 3):
            got = flux_api.em_status(bad)
            self.assertFalse(got['ok'])
            self.assertIsNone(got['status'])
            self.assertTrue(got['errors'])


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = flux_cli.main(list(argv))
    return code, out.getvalue()


class FlowTests(Work):
    def profile(self, path, **extra):
        data = dict(schema='flux.flow.profile.v1', interface=str(path), out_dir=str(self.dir / 'run'),
                    technology=str(TECH_FILE), emx=dict(mode='none'))
        data.update(extra)
        pfile = self.dir / 'profile.json'
        pfile.write_text(json.dumps(data))
        return pfile

    def test_draw_only_flow_and_status_json(self):
        path, _ = self.write_interface()
        code, text = run_cli('flow', '--profile', str(self.profile(path)), '--json')
        self.assertEqual(code, 0, text)
        result = json.loads(text)
        self.assertEqual((result['status'], result['exit_code'], result['em_status']), ('done', 0, 'not_solved'))
        status = json.loads((self.dir / 'run' / 'status.json').read_text())
        self.assertEqual((status['schema'], status['tool'], status['state']), ('vco.tool.status.v1', 'flux', 'done'))
        states = {s['id']: s['state'] for s in status['stages']}
        self.assertEqual(states['assemble'], 'done')
        self.assertEqual(states['emx'], 'skipped')
        self.assertTrue(Path(status['outputs']['interface']).is_file())
        self.assertEqual(status['em_status'], 'not_solved')
        self.assertFalse(status['passive_trusted'])
        for key in ('heartbeat', 'pid', 'pgid', 'started', 'progress', 'errors', 'error'):
            self.assertIn(key, status)
        self.assertTrue((self.dir / 'run' / 'flow.json').is_file())

    def test_solve_flow_end_to_end_with_fake_emx(self):
        calls = fake_native(self)
        path, _ = self.write_interface()
        profile = self.profile(path, native=NATIVE, technology=None,
                               emx=dict(mode='solve', options=dict(timeout_seconds=60, process_file='/p.proc')))
        code, text = run_cli('flow', '--profile', str(profile), '--json')
        self.assertEqual(code, 0, text)
        self.assertIn(('gds options', dict(timeout_seconds=60, process_file='/p.proc')), calls)     # same choice as the solve
        result = json.loads(text)
        self.assertEqual((result['status'], result['em_status'], result['trusted']), ('done', 'fresh', True))
        self.assertTrue(result['artifacts']['gds'].endswith('passive.gds'))
        self.assertEqual(flux_api.em_status(result['artifacts']['interface'])['status'], 'fresh')
        status = json.loads((self.dir / 'run' / 'status.json').read_text())
        self.assertEqual({s['state'] for s in status['stages']}, {'done'})
        self.assertTrue(status['passive_trusted'])

    def test_a_frequency_list_below_the_last_harmonic_stops_before_drawing(self):
        calls = fake_native(self)
        path, _ = self.write_interface()
        spec = dict(f_min_hz=5e8, f0_hz=1e9, f_max_hz=2e9, harmonics=3)
        for top, stopped in ((5e9, True), (6e9, False)):
            with self.subTest(top=top):
                del calls[:]
                profile = self.profile(path, native=NATIVE, technology=None,
                                       emx=dict(mode='solve', em_spec=spec, options=dict(frequencies_hz=[0, 1e9, top])),
                                       out_dir=str(self.dir / ('run%d' % (top / 1e9))))
                _code, text = run_cli('flow', '--profile', str(profile), '--json')[:2]
                codes = [e['code'] for e in json.loads(text)['errors']]
                self.assertEqual('em_band_not_covered' in codes, stopped, codes)
                self.assertEqual(not calls, stopped, calls)

    def test_resume_checks_after_a_failed_check(self):
        calls = fake_native(self)
        path, _ = self.write_interface()
        spec = dict(f_min_hz=5e8, f0_hz=1e9, f_max_hz=2e9, harmonics=3)
        profile = self.profile(path, native=NATIVE, technology=None, emx=dict(mode='solve', em_spec=spec))
        flow, run = self.dir / 'run' / 'flow.json', ('flow', '--profile', str(profile), '--json')
        self.assertEqual(run_cli(*run, '--resume-checks')[0], 2)                    # nothing there yet
        self.assertFalse(flow.exists())
        with mock.patch.object(nport_checks, 'run_pairs', return_value=dict(trusted=False, errors=['spectre'])):
            self.assertEqual(run_cli(*run)[0], 1)
        snp = self.dir / 'run' / 'emx' / 'S3' / 'x.s7p'
        solved = self.dir / 'run' / 'emx' / 'interface.flux.json'
        snp.write_bytes(b'snp')
        nport = self.dir / 'run' / 'emx' / 'nport.json'
        record = json.loads(solved.read_text())
        em = record['passive']['em']
        em.update(touchstone=str(snp), touchstone_sha256=hashlib.sha256(b'snp').hexdigest(),
                  numerics_selection=dict(band_hz=[5e8, 2e9], f0_hz=1e9, harmonics=3))
        solved.write_text(json.dumps(record))
        if not nport.exists():
            nport.write_text(json.dumps(dict(frequencies_hz=[1e9])))
        before, original = flow.read_text(), path.read_text()

        def refused(word):
            code, text = run_cli(*run, '--resume-checks')
            error = json.loads(text)['errors'][0]
            self.assertEqual((code, error['code']), (2, 'resume_refused'), text)
            self.assertIn(word, error['message'])
            self.assertEqual(flow.read_text(), before)
        with mock.patch.object(interface_v1, 'em_status', return_value='current'):
            changed = json.loads(original)
            changed['active']['legs'][0]['min_width_um'] = 1.234
            path.write_text(json.dumps(changed))
            refused('interface')
            path.write_text(original)
            snp.write_bytes(b'other')
            refused('S-parameter')
            snp.write_bytes(b'snp')
            self.profile(path, native=NATIVE, technology=None, emx=dict(mode='solve', em_spec=dict(spec, f0_hz=1.5e9)))
            refused('em_spec')
            self.profile(path, native=NATIVE, technology=None, emx=dict(mode='solve', em_spec=spec, options=dict(frequencies_hz=[3e9])))
            refused('frequencies')
            self.profile(path, native=NATIVE, technology=None, emx=dict(mode='solve', em_spec=spec))
            del calls[:]
            code, text = run_cli(*run, '--resume-checks')
        self.assertEqual(code, 0, text)
        self.assertEqual(calls, ['run_pairs', ('band', [1.0])])                      # no drawing, no solve
        result, receipt = json.loads(text), json.loads(flow.read_text())
        self.assertEqual((receipt['status'], receipt['trusted'], receipt['em_status'], receipt['errors']), ('done', True, 'fresh', []))
        self.assertEqual(receipt['checks_resumed']['errors'][0]['code'], 'nport_checks_failed')
        self.assertEqual(receipt['artifacts']['interface'], 'emx/interface.flux.json')
        self.assertTrue(Path(result['artifacts']['interface']).is_file())
        self.assertEqual({s['state'] for s in receipt['stages']}, {'done'})
        before = flow.read_text()
        refused('did not stop')                                                     # a finished run is left alone

    def test_relative_paths_and_overrides(self):
        path, _ = self.write_interface()
        data = dict(interface='interface.json', out_dir='rel_out', technology=str(TECH_FILE), emx=dict(mode='solve'))
        (self.dir / 'p.json').write_text(json.dumps(data))
        code, text = run_cli('flow', '--profile', str(self.dir / 'p.json'), '--no-emx', '--json')
        self.assertEqual(code, 0, text)
        self.assertTrue((self.dir / 'rel_out' / 'status.json').is_file())
        code, text = run_cli('flow', '--profile', str(self.dir / 'p.json'), '--no-emx', '--out-dir', str(self.dir / 'o2'))
        self.assertEqual(code, 0, text)
        self.assertTrue((self.dir / 'o2' / 'status.json').is_file())

    def test_exit_codes(self):
        path, _ = self.write_interface()
        # 2: unreadable profile, invalid profile, unreadable interface, missing native dependency
        self.assertEqual(run_cli('flow', '--profile', str(self.dir / 'nope.json'), '--json')[0], 2)
        bad = self.dir / 'bad.json'
        bad.write_text('{"interface": 1, "bogus": 2}')
        code, text = run_cli('flow', '--profile', str(bad), '--json')
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(text)['errors'][0]['code'], 'invalid_profile')
        missing = self.profile(self.dir / 'absent.json')
        code, text = run_cli('flow', '--profile', str(missing), '--json')
        self.assertEqual(code, 2, text)
        self.assertEqual(json.loads((self.dir / 'run' / 'status.json').read_text())['state'], 'failed')
        # 1: the assembly is refused
        iface = ti.interface()
        iface['active']['legs'][0].update(min_length_um=500, min_width_um=12)
        refused = self.dir / 'refused.json'
        refused.write_text(json.dumps(iface))
        profile = self.profile(refused, out_dir=str(self.dir / 'run1'))
        code, text = run_cli('flow', '--profile', str(profile), '--json')
        self.assertEqual(code, 1, text)
        status = json.loads((self.dir / 'run1' / 'status.json').read_text())
        self.assertEqual(status['state'], 'failed')
        self.assertIn('assembly_min_leg_width', [e['code'] for e in status['errors']])
        self.assertEqual({s['id']: s['state'] for s in status['stages']}['assemble'], 'failed')
        # em-status: 0 fresh / 1 stale or missing / 2 unreadable
        self.assertEqual(run_cli('em-status', '--interface', str(path), '--json')[0], 1)
        self.assertEqual(run_cli('em-status', '--interface', str(self.dir / 'absent.json'), '--json')[0], 2)

    def test_cancel_by_sigterm_gives_exit_3(self):
        path, _ = self.write_interface()
        profile = json.loads(self.profile(path).read_text())

        def slow(*args, **kwargs):
            threading.Timer(0.3, lambda: os.kill(os.getpid(), 15)).start()
            time.sleep(10)
        with mock.patch.object(flux_flow, 'passive_top_build', slow):
            result = flux_api.passive_top_flow(profile, status_interval=0.1)
        self.assertEqual((result['status'], result['exit_code']), ('cancelled', 3))
        self.assertEqual(json.loads((self.dir / 'run' / 'status.json').read_text())['state'], 'cancelled')

    def test_cancel_file_and_heartbeat(self):
        path, _ = self.write_interface()
        profile = json.loads(self.profile(path).read_text())
        beats = []

        def slow(*args, **kwargs):
            run = self.dir / 'run'
            first = json.loads((run / 'status.json').read_text())['heartbeat']
            time.sleep(1.1)
            beats.append((first, json.loads((run / 'status.json').read_text())['heartbeat']))
            (run / 'control').mkdir()
            (run / 'control' / 'cancel').write_text('')
            time.sleep(10)
        with mock.patch.object(flux_flow, 'passive_top_build', slow):
            result = flux_api.passive_top_flow(profile, status_interval=0.2)
        self.assertEqual(result['exit_code'], 3)
        self.assertNotEqual(beats[0][0], beats[0][1])

    def test_yaml_is_json_only_without_pyyaml(self):
        text = self.dir / 'p.yaml'
        text.write_text('interface: x\n')
        if flux_flow._has_yaml():
            self.skipTest('PyYAML is installed')
        code, out = run_cli('flow', '--profile', str(text), '--json')
        self.assertEqual(code, 2)
        self.assertIn('PyYAML', out)


class DescribeTests(Work):
    def test_describe_schema(self):
        code, text = run_cli('describe', '--json')
        self.assertEqual(code, 0)
        data = json.loads(text)
        self.assertEqual((data['tool'], data['contract'], data['contract_revision']), ('flux', 'vco.tool.contract.v1.6', '1.6'))
        for key in ('version', 'commit', 'schemas', 'api', 'commands', 'stages', 'requires', 'exit_codes', 'command_wrapper',
                    'status', 'capabilities', 'catalog_sha256', 'em_dep_version', 'blocks', 'kinds', 'depends'):
            self.assertIn(key, data)
        self.assertEqual(data['schemas']['status'], 'vco.tool.status.v1')
        self.assertEqual(data['schemas']['profile'], 'flux.flow.profile.v1')
        names = {item['name']: item['available'] for item in data['api']}
        for name in ('passive_top_build', 'passive_top_emx', 'em_status', 'passive_top_flow', 'describe'):
            self.assertTrue(names[name], name)
        self.assertEqual(sorted(data['exit_codes']), ['0', '1', '2', '3'])
        self.assertEqual(data['commit'], flux_api.version()['commit'])
        self.assertEqual(data['em_dep_version'], interface_v1.EM_DEP_VERSION)
        wrapper = data['command_wrapper']
        self.assertEqual((wrapper['env'], wrapper['option'], wrapper['placeholders']),
                         ('VCO_COMMAND_WRAPPER', '--command-wrapper', ['{resource}', '{library}']))
        self.assertEqual(sorted(wrapper['resources']), ['emx', 'spectre', 'strmout', 'virtuoso'])
        self.assertEqual(wrapper['active'], [])
        self.assertIn('flow', data['commands'])
        self.assertEqual({row['kind'] for row in data['stages']}, {'em'})
        for name, row in data['commands'].items():
            for key in ('summary', 'inputs', 'outputs', 'resources', 'consumes', 'produces'):
                self.assertIn(key, row, name)
            self.assertLessEqual(set(row['resources']), set(command_hook.RESOURCES), name)

    def test_describe_lists_exactly_the_commands_of_the_cli(self):
        parser = flux_cli._parser()
        commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
        self.assertEqual(len(flux_flow.COMMANDS), len({row[0] for row in flux_flow.COMMANDS}))
        described = flux_flow._commands()
        self.assertEqual(sorted(described), sorted(commands))
        for name, command in commands.items():
            row = described[name]
            self.assertTrue(row['summary'], name)
            known = {option for action in command._actions for option in action.option_strings}
            named = set(re.findall(r'--[a-z][a-z-]*', row['usage']))
            self.assertLessEqual(named, known, name)
            required = {action.option_strings[-1] for action in command._actions if action.required}
            self.assertLessEqual(required, named, name)

    def test_blocks_kinds_and_depends(self):
        data = flux_api.describe()
        self.assertEqual(sorted(data['blocks'][0]['structures']), sorted(s['id'] for s in flux_api.catalog()['structures']))
        self.assertEqual(data['kinds'], ['passive', 'solver'])
        depends = {row['tool']: row for row in data['depends']}
        self.assertEqual(sorted(depends), ['fmp', 'vco-shared'])
        self.assertEqual(depends['vco-shared']['version'], (ROOT / '_vendor' / 'vco_shared' / 'VERSION').read_text().strip())
        for row in depends.values():
            self.assertTrue(row['use'] and isinstance(row['optional'], bool))
        with mock.patch.dict(os.environ, FLUX_FMP_ROOT='/nonexistent'):          # a missing fitter is a fact, not an error
            row = next(row for row in flux_api.describe()['depends'] if row['tool'] == 'fmp')
        self.assertEqual((row['found'], row['found_version']), (False, None))

    def test_files_handed_over_by_hand(self):
        """consumes / produces use the registered tool names and options that exist; the table in the API document is the same."""
        data = flux_api.describe()
        rows = data['commands']
        self.assertLessEqual(set(flux_flow.HANDOVER), set(data['commands']))
        tools = {'ds', 'autodesign', 'layout-gen', 'flux', 'fmp', 'rc-annot', 'lrcopt', 'user', 'pdk'}
        formats = {'gds', 'cdl', 'touchstone', 'dspf', 'spectre', 'oa', 'json'}
        described = set()
        for name, row in rows.items():
            for way, items, ends, place in (('reads', row['consumes'], 'from', 'arg'), ('writes', row['produces'], 'to', 'path')):
                for item in items:
                    self.assertTrue(('schema' in item) != (item.get('format') in formats), (name, item))
                    self.assertTrue(item[ends] and set(item[ends]) <= tools, (name, item))
                    if item[place].startswith('--'):
                        self.assertIn(item[place], row['usage'], name)
                    if way == 'reads':
                        self.assertIsInstance(item['required'], bool)
                    where = '`%s`%s' % (item[place], '' if item.get('required', True) else ' (optional)')
                    described.add((name, way, item.get('schema') or item['format'], where, ', '.join(item[ends])))
        text = (ROOT / 'docs' / 'FLUX_API.md').read_text(encoding='utf-8').split('#### Handing files over by hand')[1].split('\n### ')[0]
        table = [tuple(cell.strip() for cell in line.strip().strip('|').split('|')) for line in text.splitlines() if line.startswith('| `')]
        self.assertEqual(len(table), len(set(table)))
        self.assertEqual({(a.strip('`'), b, c.strip('`'), d, e) for a, b, c, d, e in table}, described)

    def test_describe_does_not_swallow_a_failure(self):
        with mock.patch.object(flux_api, 'version', side_effect=AttributeError('boom')):
            code, text = run_cli('describe', '--json')
        data = json.loads(text)
        self.assertEqual((code, data['ok']), (2, False))
        self.assertIn('boom', data['errors'][0]['message'])

    def test_old_python_is_refused_with_a_json_error(self):
        with mock.patch.object(flux_cli.sys, 'version_info', (3, 6, 8, 'final', 0)):
            code, text = run_cli('catalog', '--json')
        data = json.loads(text)
        self.assertEqual((code, data['ok'], data['errors'][0]['code']), (2, False, 'missing_dependency'))


class ReceiptTests(Work):
    def test_flow_json_producer_relative_paths_and_status_kind(self):
        path, _ = self.write_interface()
        out = self.dir / 'run'
        profile = dict(interface=str(path), out_dir=str(out), technology=str(TECH_FILE), emx=dict(mode='none'))
        result = flux_api.passive_top_flow(profile, install_signals=False)
        self.assertEqual(result['exit_code'], 0, result['errors'])
        written = json.loads((out / 'flow.json').read_text())
        self.assertEqual(sorted(written['producer']), ['commit', 'dirty', 'tool', 'version'])
        self.assertIn('/artifacts/interface', written['relative_paths'])
        self.assertEqual(written['artifacts']['interface'], 'interface.flux-geometry.json')
        self.assertTrue(os.path.isabs(result['artifacts']['interface']))
        status = json.loads((out / 'status.json').read_text())
        self.assertEqual(({row['kind'] for row in status['stages']}, status['exit_code']), ({'em'}, 0))
        outside = flux_flow._receipt(dict(a='/elsewhere/x', b=[str(out / 'y')]), out)
        self.assertEqual((outside['a'], outside['b'], outside['relative_paths']), ('/elsewhere/x', ['y'], ['/b/0']))


class DrawOnlyTests(Work):
    def test_only_a_draw_only_flow_streams_without_a_process_file(self):
        fake_native(self)
        path, _ = self.write_interface()
        seen = []
        real = passive_top.export_gds

        def export(*args, **kwargs):
            seen.append(getattr(emx_adapter._DRAWING, 'active', False))
            return real(*args, **kwargs)
        with mock.patch.object(passive_top, 'export_gds', export):
            for mode in ('none', 'solve'):
                flux_api.passive_top_flow(dict(interface=str(path), out_dir=str(self.dir / mode), native=NATIVE,
                                               emx=dict(mode=mode)), install_signals=False)
        self.assertEqual(seen, [True, False])
        self.assertFalse(getattr(emx_adapter._DRAWING, 'active', False))


class WrapperFailureTests(Work):
    def broken_wrapper(self):
        script = self.dir / 'broken.sh'
        script.write_text('#!/bin/sh\necho "lock service: no holder" >&2\nexit 2\n')
        script.chmod(0o755)
        return script

    def test_virtuoso_wrapper_failure_is_named(self):
        script = self.broken_wrapper()
        command_hook.configure('%s {resource} --' % script)
        user = pwd.getpwuid(os.geteuid()).pw_name
        (self.dir / 'cds.lib').write_text('x\n')
        (self.dir / 'job').mkdir()
        runtime = {'workspace': str(self.dir), 'cds_lib': str(self.dir / 'cds.lib'), 'virtuoso': '/bin/false', 'user': user,
                   'environment': {}, 'env_file': None, 'helper_dirs': []}
        with self.assertRaises(command_hook.WrapperError) as caught:
            cadence.run_skill('x\n', str(self.dir), self.dir / 'job', runtime=runtime)
        issue = flux_flow._exc_issue(caught.exception, 'native_unavailable')
        self.assertEqual(issue['code'], 'command_wrapper_failed')
        for text in (str(script), 'virtuoso', 'lock service: no holder'):
            self.assertIn(text, issue['message'])

    def test_stage_distinguishes_wrapper_and_tool_failure(self):
        script = self.broken_wrapper()
        runtime = dict(workspace=str(self.dir), user=pwd.getpwuid(os.geteuid()).pw_name, env_file=None, helper_dirs=[],
                       environment={})
        ok = self.dir / 'ok.sh'
        ok.write_text('#!/bin/sh\nexec "$@"\n')
        ok.chmod(0o755)
        with mock.patch.dict(os.environ, {'TFGEN_ALLOW_ROOT': '1'}):
            for wrapper, expected in ((script, command_hook.ERROR_CODE), (ok, 'other')):
                command_hook.configure([str(wrapper)])
                run_dir = self.dir / wrapper.stem
                run_dir.mkdir()
                with self.assertRaises(RuntimeError) as caught:
                    emx_adapter._run_stage(dict(inputs={}, stages=[], run_dir=str(run_dir)), 'stream', ['/bin/false'],
                                           runtime, 30)
                self.assertEqual(command_hook.error_code(caught.exception, 'other'), expected)


class WrapperTests(Work):
    def fake_wrapper(self, name='wrap.sh'):
        log = self.dir / (name + '.log')
        script = self.dir / name
        script.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> ' + str(log) + '\nwhile [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n')
        script.chmod(0o755)
        return script, log

    def test_prefix_format(self):
        # no hook: the argv is returned verbatim (also a list that is not the same object)
        argv = ['a', 'b c', '--x']
        self.assertEqual(command_hook.wrap_argv(argv, 'emx'), ['a', 'b c', '--x'])
        self.assertIsNot(command_hook.wrap_argv(argv, 'emx'), argv)
        self.assertFalse(command_hook.active())
        # plain prefix: verbatim, no '--' is added
        command_hook.configure('lock run x')
        self.assertEqual(command_hook.wrap_argv(['a', 'b'], 'emx'), ['lock', 'run', 'x', 'a', 'b'])
        # the caller's own separator is kept, once
        command_hook.configure('lock run x --')
        self.assertEqual(command_hook.wrap_argv(['a', 'b'], 'emx'), ['lock', 'run', 'x', '--', 'a', 'b'])
        # {resource}, quoted words, JSON array
        command_hook.configure('lock run "eda:{resource}" --wait 60 --')
        self.assertEqual(command_hook.wrap_argv(['a'], 'spectre'), ['lock', 'run', 'eda:spectre', '--wait', '60', '--', 'a'])
        command_hook.configure('["lock", "two words {resource}", "--"]')
        self.assertEqual(command_hook.wrap_argv(['a'], 'virtuoso'), ['lock', 'two words virtuoso', '--', 'a'])
        command_hook.configure(['w', 'two words', 'r={resource}'])
        self.assertEqual(command_hook.prefix('strmout'), ['w', 'two words', 'r=strmout'])
        command_hook.configure(None)
        with mock.patch.dict(os.environ, {command_hook.ENV: 'envwrap {resource} --'}):
            self.assertEqual(command_hook.wrap_argv(['a'], 'emx'), ['envwrap', 'emx', '--', 'a'])
            command_hook.configure('')                      # explicit "none" beats the environment
            self.assertEqual(command_hook.wrap_argv(['a'], 'emx'), ['a'])
            command_hook.configure([])
            self.assertEqual(command_hook.wrap_argv(['a'], 'emx'), ['a'])
        with self.assertRaises(ValueError):
            command_hook.configure('["unterminated')
            command_hook.prefix()
        command_hook.configure(None)
        with self.assertRaises(ValueError):
            command_hook.configure('"unterminated')
            command_hook.prefix()
        command_hook.configure(None)

    def test_resource_names_of_the_stages(self):
        optional = {s: 'emx' for s in em_solver.stages() if s != 'emx'}      # stages of installed site solver profiles
        self.assertEqual({s: command_hook.resource_of(s) for s in
                          ('emx', 'stream', 'source', 'source-retry2', 'version') + tuple(optional)},
                         dict(optional, **{'emx': 'emx', 'stream': 'strmout', 'source': 'virtuoso',
                                           'source-retry2': 'virtuoso', 'version': None}))
        self.assertEqual(sorted(command_hook.RESOURCES), ['emx', 'spectre', 'strmout', 'virtuoso'])

    def snapshot(self, workspace, virtuoso):
        user = pwd.getpwuid(os.geteuid()).pw_name
        return {'workspace': str(workspace), 'cds_lib': str(workspace / 'cds.lib'), 'virtuoso': str(virtuoso), 'user': user,
                'environment': {}, 'env_file': None, 'helper_dirs': []}

    def run_virtuoso(self, tag):
        workspace = self.dir / ('ws' + tag)
        workspace.mkdir()
        (workspace / 'cds.lib').write_text('x\n')
        tool = self.dir / 'virtuoso'
        tool.write_text('#!/bin/sh\necho "TFGEN_PDK_SUCCESS"\n')
        tool.chmod(0o755)
        job = self.dir / ('job' + tag)
        job.mkdir()
        seen = []
        real = cadence.subprocess.Popen

        def spy(args, *a, **kw):
            seen.append(list(args))
            return real(args, *a, **kw)
        with mock.patch.object(cadence.subprocess, 'Popen', spy):
            output = cadence.run_skill('x\n', str(workspace), job, runtime=self.snapshot(workspace, tool))
        self.assertIn('TFGEN_PDK_SUCCESS', output)
        return next(args for args in seen if str(tool) in args)       # not the private display, which may start here

    def test_virtuoso_command_is_wrapped_and_unwrapped_argv_is_unchanged(self):
        plain = self.run_virtuoso('a')
        self.assertNotIn('wrap.sh', ' '.join(plain))
        wrapper, log = self.fake_wrapper()
        command_hook.configure('%s tag:{resource} --' % wrapper)
        wrapped = self.run_virtuoso('b')
        self.assertEqual(wrapped[:3], [str(wrapper), 'tag:virtuoso', '--'])
        self.assertEqual(len(wrapped), len(plain) + 3)
        # same command behind the prefix (only the job directory differs)
        self.assertEqual([a.replace('jobb', 'jobX').replace('wsb', 'wsX') for a in wrapped[3:]],
                         [a.replace('joba', 'jobX').replace('wsa', 'wsX') for a in plain])
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith('tag:virtuoso -- '))

    def runtime(self):
        name = pwd.getpwuid(os.geteuid()).pw_name
        return dict(workspace=str(self.dir), cds_lib=str(self.dir / 'cds.lib'), virtuoso='v', user=name, env_file=None,
                    helper_dirs=[], environment={})

    def job(self, tag):
        run_dir = self.dir / ('emx' + tag)
        run_dir.mkdir()
        return dict(inputs={}, stages=[], run_dir=str(run_dir))

    def test_emx_stage_is_wrapped_probes_are_not(self):
        env = {'TFGEN_ALLOW_ROOT': '1'}
        wrapper, log = self.fake_wrapper('emxwrap.sh')
        with mock.patch.dict(os.environ, env):
            self.assertEqual(emx_adapter._native_command(['emx', '--x'], self.runtime())[0][-2:], ['emx', '--x'])
            plain = emx_adapter._native_command(['emx', '--x'], self.runtime())[0]
            command_hook.configure('%s emx-tag --' % wrapper)
            wrapped = emx_adapter._native_command(['emx', '--x'], self.runtime())[0]
            self.assertEqual(wrapped, [str(wrapper), 'emx-tag', '--'] + plain)
            command_hook.configure('%s tag:{resource} --' % wrapper)
            for resource in ('emx', 'virtuoso', 'strmout'):
                got = emx_adapter._native_command(['x'], self.runtime(), resource=resource)[0]
                self.assertEqual(got, [str(wrapper), 'tag:' + resource, '--'] + plain[:-2] + ['x'])
            self.assertEqual(emx_adapter._native_command(['x'], self.runtime(), queue=False)[0], plain[:-2] + ['x'])
            command_hook.configure('%s emx-tag --' % wrapper)
            probe = emx_adapter._native_command(['emx', '--version'], self.runtime(), queue=False)[0]
            self.assertNotIn(str(wrapper), probe)
            # the real stage runner: the fake wrapper really ran the command
            command_hook.configure('%s {resource} --' % wrapper)
            optional = [s for s in em_solver.stages() if s not in ('emx', 'external', 'submit')]
            for stage in ['emx', 'stream'] + optional + ['source', 'source-retry1', 'version']:
                job = self.job(stage)
                emx_adapter._run_stage(job, stage, [sys.executable, '-c', 'print("stage-ran")'], self.runtime(), 30)
                self.assertEqual(job['stages'][0]['exit_code'], 0)
                logs = list((Path(job['run_dir']) / 'logs').glob('*.log'))
                self.assertTrue(any('stage-ran' in p.read_text() for p in logs), stage)
        lines = log.read_text().splitlines()
        # one wrapped run per stage with its own resource name; the version stage is a probe and not wrapped
        self.assertEqual([line.split(' ', 2)[0] for line in lines],
                         ['emx', 'strmout'] + ['emx'] * len(optional) + ['virtuoso', 'virtuoso'])
        self.assertTrue(all(line.split(' ', 2)[1] == '--' for line in lines))

    def test_every_native_entry_goes_through_the_hook(self):
        """cadence.run_skill, the emx_adapter stage entry and nport_checks' Spectre run all call command_hook."""
        for module, name in ((cadence, 'run_skill'), (emx_adapter, '_native_command'), (nport_checks, 'spectre_q')):
            source = Path(module.__file__).read_text()
            body = source.split('def %s(' % name, 1)[1].split('\ndef ', 1)[0]
            self.assertIn('command_hook.wrap_argv', body, '%s.%s' % (module.__name__, name))

    def test_spectre_run_is_wrapped(self):
        wrapper, log = self.fake_wrapper('spwrap.sh')
        command_hook.configure('%s {resource} --' % wrapper)
        calls = []
        real = nport_checks.subprocess.run

        def spy(argv, **kw):
            calls.append(list(argv))
            return real(['true'], **kw)
        spectre = self.dir / 'spectre'
        spectre.write_text('#!/bin/sh\n')
        spectre.chmod(0o755)
        with mock.patch.dict(os.environ, {'TFGEN_SPECTRE': str(spectre)}), \
             mock.patch.object(nport_checks.subprocess, 'run', spy), \
             mock.patch.object(nport_checks, 'cadence_env', lambda: None):
            nport_checks.spectre_q(self.dir / 'x.snp', ['a', 'b'], ('a', 'b'), [], [1.0], self.dir / 'spw')
        self.assertEqual(calls[0][:3], [str(wrapper), 'spectre', '--'])
        self.assertEqual(calls[0][3:5], ['bash', '-c'])

    def test_spectre_is_tried_before_the_solve(self):
        spectre = self.dir / 'spectre'
        with mock.patch.dict(os.environ, {'TFGEN_SPECTRE': str(spectre)}), mock.patch.object(nport_checks, 'cadence_env', lambda: None):
            os.environ.pop('CDS_AUTO_64BIT', None)
            spectre.write_text('#!/bin/sh\n[ "$CDS_AUTO_64BIT" = ALL ] && grep -q resistor "$1"\n')
            spectre.chmod(0o755)
            self.assertEqual(nport_checks.spectre_problem(), '')
            spectre.write_text('#!/bin/sh\necho "error while loading shared libraries: libelf.so.1"; exit 127\n')
            self.assertIn('libelf.so.1', nport_checks.spectre_problem())
            path, _ = self.write_interface()
            profile = dict(interface=str(path), out_dir=str(self.dir / 'early'), native=NATIVE, emx=dict(mode='solve'))
            with mock.patch.object(flux_flow, 'passive_top_build', side_effect=AssertionError('nothing is drawn')):
                state, errors = flux_flow._run_flow(flux_flow.normalize_profile(profile)[0], mock.Mock(), {})
            self.assertEqual((state, errors[0]['code']), ('failed', 'spectre_unavailable'))

    def test_flow_with_and_without_wrapper(self):
        """The wrapper of a profile / --command-wrapper is installed for the run and removed afterwards."""
        fake_native(self)
        path, _ = self.write_interface()
        seen = []

        real = flux_flow.passive_top_build

        def build(*args, **kwargs):
            seen.append(command_hook.prefix())
            return real(*args, **kwargs)
        profile = dict(interface=str(path), out_dir=str(self.dir / 'r1'), technology=str(TECH_FILE), emx=dict(mode='none'))
        (self.dir / 'p.json').write_text(json.dumps(profile))
        with mock.patch.object(flux_flow, 'passive_top_build', build):
            self.assertEqual(run_cli('flow', '--profile', str(self.dir / 'p.json'), '--json')[0], 0)
            self.assertEqual(run_cli('flow', '--profile', str(self.dir / 'p.json'), '--json', '--out-dir', str(self.dir / 'r2'),
                                     '--command-wrapper', '["lockit", "{resource}", "--"]')[0], 0)
        self.assertEqual(seen, [[], ['lockit', '', '--']])
        self.assertEqual(command_hook.prefix(), [])

    def test_wrapper_source_precedence(self):
        """option > VCO_COMMAND_WRAPPER > profile; '' / [] from a higher source switches wrapping off."""
        fake_native(self)
        path, _ = self.write_interface()
        seen = []
        real = flux_flow.passive_top_build

        def build(*args, **kwargs):
            seen.append(command_hook.prefix('emx'))
            return real(*args, **kwargs)

        def run(profile_wrapper, option=None, env=None, n=[0]):
            n[0] += 1
            profile = dict(interface=str(path), out_dir=str(self.dir / ('p%d' % n[0])), technology=str(TECH_FILE),
                           emx=dict(mode='none'))
            if profile_wrapper is not None:
                profile['command_wrapper'] = profile_wrapper
            environ = {} if env is None else {command_hook.ENV: env}
            with mock.patch.dict(os.environ, environ), mock.patch.object(flux_flow, 'passive_top_build', build):
                if env is None:
                    os.environ.pop(command_hook.ENV, None)
                flux_flow.passive_top_flow(profile, command_wrapper=option, install_signals=False)
            return seen[-1]

        self.assertEqual(run('prof {resource} --'), ['prof', 'emx', '--'])                      # profile alone
        self.assertEqual(run(['prof', '{resource}', '--']), ['prof', 'emx', '--'])              # profile as a JSON array
        self.assertEqual(run('prof --', env='envw --'), ['envw', '--'])                         # env beats profile
        self.assertEqual(run('prof --', env='envw --', option='opt --'), ['opt', '--'])         # option beats both
        self.assertEqual(run('prof --', option=['opt', '{resource}']), ['opt', 'emx'])
        self.assertEqual(run('prof --', env='envw --', option=''), [])                          # '' / [] switch off
        self.assertEqual(run('prof --', env='envw --', option=[]), [])
        self.assertEqual(run('prof --', env=''), [])                                            # empty env hides the profile
        self.assertEqual(run('prof --', env='[]'), [])
        # the CLI option reaches the flow the same way (configured before the flow starts)
        command_hook.configure('cli --')
        self.assertEqual(run('prof --', env='envw --'), ['cli', '--'])
        self.assertEqual(run('prof --'), ['cli', '--'])
        command_hook.configure(None)
        self.assertEqual(command_hook.prefix(), [])
        self.assertEqual(flux_flow.describe()['command_wrapper']['precedence'],
                         ['--command-wrapper', 'VCO_COMMAND_WRAPPER', 'profile command_wrapper'])


if __name__ == '__main__':
    unittest.main()
