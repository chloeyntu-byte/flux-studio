"""per-cut via rules, replay needs the job proc, nport_checks replacement / trust, one shared-declaration
normaliser, EM port contract rebuilt from the assembly, frozen output hashes, S3 port numerics, companion nport."""
import copy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import emx_adapter
import flux_api
import interface_v1
import magconn
import nport_checks
import passive_top
import test_emx_adapter as _adapter_tests
adapter_geometry = _adapter_tests.geometry
from test_interface_v1 import TECH, fake_nport, interface
from test_keepouts_and_magconn import _gds, rect
from test_magconn_stack_and_labels import ENGINES, MAP, STACK, poly, port
from test_proc_conductors_and_shared_ground import PROC

TWO_WELL_PROC = PROC.replace('via psub m1 26 ohms/via cont*psub', 'via psub m1 26 ohms/via cont*psub\nvia nsub m1 26 ohms/via cont*nsub') \
    .replace('define psub=L11T0*L12T0', 'define psub=L11T0*L12T0\ndefine nsub=L11T0*L13T0') \
    .replace('conductor 0.1 15.3 ohms/sq po', 'conductor 0.086 16 ohms/sq psub\nconductor 0.086 16 ohms/sq nsub\nconductor 0.1 15.3 ohms/sq po')


def mapping():
    m = dict(MAP)
    m.update({('PO', 'drawing'): (157, 0), ('CO', 'drawing'): (160, 0), ('M1', 'drawing'): (161, 0), ('M1', 'pin'): (171, 0)})
    return m


class PerCutViaTests(unittest.TestCase):
    """A1: one CO cut serves PO-M1, psub-M1 and nsub-M1; a valid PO/M1 contact is not dangling."""
    def test_single_po_contact(self):
        geometry = dict(polygons=[poly('P', rect(0, 0, 10, 2), layer='M1')], vias=[],
                        ports=[port('A', 'P', [[0, 0], [2, 2]], layer='M1')])
        cells = dict(TOP=dict(polys=[(161, 0, rect(0, 0, 10, 2)), (157, 0, rect(2.5, 0.5, 4, 1.5)), (160, 0, rect(3.05, 0.85, 3.25, 1.05))],
                              texts=[(171, 0, 'A', (1, 1))]))
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp) / 'stack.proc'
            proc.write_text(TWO_WELL_PROC)
            spec = magconn.gds_spec(geometry, mapping(), STACK, proc=proc)
            path = Path(tmp) / 'c.gds'
            path.write_bytes(_gds(cells))
            for method in ENGINES:
                with self.subTest(method=method):
                    report = magconn.check_gds(path, spec, method=method, top='TOP', process_file=proc)
                    self.assertEqual(report['dangling_count'], 0, report['dangling_vias'])
                    self.assertTrue(report['ok'], report['problems'])
                    bad = copy.deepcopy(cells)
                    bad['TOP']['polys'][1] = (157, 0, rect(5.5, 0.5, 7, 1.5))                 # PO moved off the cut
                    path.write_bytes(_gds(bad))
                    report = magconn.check_gds(path, spec, method=method, top='TOP', process_file=proc)
                    self.assertEqual(report['dangling_count'], 1)
                    self.assertEqual(len(report['dangling_vias'][0]['rules']), 3)
                    path.write_bytes(_gds(cells))


class ReplayProcTests(unittest.TestCase):
    """B5: a replay needs the job's proc in the spec."""
    def test_refused(self):
        geometry = dict(polygons=[poly('P', rect(0, 0, 10, 2))], vias=[], ports=[port('A', 'P', [[0, 0], [2, 2]])])
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp) / 'stack.proc'
            proc.write_text(TWO_WELL_PROC)
            other = Path(tmp) / 'other.proc'
            other.write_text(TWO_WELL_PROC)
            path = Path(tmp) / 'c.gds'
            path.write_bytes(_gds(dict(TOP=dict(polys=[(169, 2, rect(0, 0, 10, 2))], texts=[(179, 0, 'A', (1, 1))]))))
            spec = magconn.gds_spec(geometry, MAP, STACK, proc=proc)
            self.assertTrue(magconn.check_gds(path, spec, top='TOP', process_file=proc)['ok'])
            with self.assertRaisesRegex(ValueError, 'not the job process file'):
                magconn.check_gds(path, spec, top='TOP', process_file=other)
            spec.pop('proc')
            with self.assertRaisesRegex(ValueError, 'no proc entry'):
                magconn.check_gds(path, spec, top='TOP', process_file=proc)


class SharedNormaliserTests(unittest.TestCase):
    """A3: one structural check / canonical form."""
    def test_normalize(self):
        self.assertEqual(magconn.normalize_shared([['B', 'A', 'A'], ['A', 'B']]), [['A', 'B']])
        for bad in ([['A', 1]], [['A']], 'AB', [{'a': 1}], [['A', '']]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    magconn.normalize_shared(bad)

    def test_em_status_tolerates_malformed_and_duplicates(self):
        iface = interface()
        iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(iface)
        asm = interface_v1.assembly_from_interface(iface)
        asm['rings'].append(dict(width=10, layer='AP', pin='VDD_RING', outer=[[-200.0, -290.0], [200.0, 410.0]], role='vdd_ac_ground'))
        nets = sorted({p['net'] for p in flux_api.generate_assembly(asm, TECH)['em']['geometry']['polygons'] if p.get('part') == 'ring'})
        asm['options']['shared_ground_conductors'] = [[nets[0], nets[1], nets[0]]]       # duplicate name
        out = flux_api.generate_assembly(asm, TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(passive_top.em_shared(out['em']), [sorted(nets[:2])])
        passive = interface_v1.passive_section(out, fake_nport(out, touchstone='a.s7p'))
        contract = passive['em_contract']
        self.assertEqual(contract['shared_ground_conductors'], [sorted(nets[:2])])
        broken = dict(passive, options=dict(passive['options'], shared_ground_conductors=[['X', 1]]))
        stored = dict(iface, passive=broken)
        self.assertEqual(interface_v1.em_status(stored), 'stale')          # no TypeError


class VerifiedEmTests(unittest.TestCase):
    """A4: the EM port contract is rebuilt from the assembly; a moved PGS_GND or reordered signals are refused."""
    def test_tampered_em(self):
        iface = interface()
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        passive_top.verified_em(out)
        for change in ('signals', 'grounds', 'protocol'):
            with self.subTest(change=change):
                t = copy.deepcopy(out)
                if change == 'signals':
                    t['em']['signals'] = t['em']['signals'][::-1]
                elif change == 'grounds':
                    t['em']['signals'] = t['em']['signals'] + t['em']['grounds']
                    t['em']['grounds'] = []
                else:
                    t['em']['protocol'] = 'fixed_ground_pins' if t['em']['protocol'] == 'local_returns' else 'local_returns'
                with self.assertRaises(ValueError):
                    passive_top.verified_em(t)


class FrozenOutputTests(unittest.TestCase):
    """B6: nport metadata and the write-back check the frozen GDS / SNP hashes, port order and frequencies."""
    def test_job_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            gds, snp = Path(tmp) / 'layout.gds', Path(tmp) / 'r.s2p'
            gds.write_bytes(b'gds')
            snp.write_text('# Hz S RI R 50\n')
            job = dict(status='completed', outputs=dict(gds=str(gds), touchstone=str(snp)),
                       output_sha256=dict(gds=emx_adapter._hash(str(gds)), touchstone=emx_adapter._hash(str(snp))),
                       gds_audit=dict(sha256=emx_adapter._hash(str(gds))))
            passive_top.check_job_outputs(job)
            gds.write_bytes(b'gds + 20 um2 of M9')
            with self.assertRaisesRegex(ValueError, 'not the file the job produced'):
                passive_top.check_job_outputs(job)

    def test_write_back(self):
        iface = interface()
        iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(iface)
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        with tempfile.TemporaryDirectory() as tmp:
            snp = Path(tmp) / 'r.s7p'
            snp.write_text('solved\n')
            nport = fake_nport(out, touchstone=str(snp))
            nport['touchstone_sha256'] = emx_adapter._hash(str(snp))
            nport['solver']['definitions'] = [dict(pin=n, driven=True) for n in out['em']['signals']]
            nport['solver_fingerprint'] = passive_top.digest(nport['solver'])
            nport['fingerprint'] = passive_top.combined_fingerprint(nport['inputs_fingerprint'], nport['solver_fingerprint'])
            nport['frequencies_hz'] = list(nport['solver']['frequencies_hz'])
            interface_v1.write_passive(iface, out, nport)
            for change in ('file', 'ports', 'frequencies'):
                with self.subTest(change=change):
                    bad = copy.deepcopy(nport)
                    if change == 'file':
                        bad['touchstone_sha256'] = '0' * 64
                    elif change == 'ports':
                        bad['ports'] = bad['ports'][::-1]
                    else:
                        bad['frequencies_hz'] = [2e9]
                    with self.assertRaises(ValueError):
                        interface_v1.write_passive(iface, out, bad)


class NportChecksReplaceTests(unittest.TestCase):
    """A2 / D8: a failed or partial Spectre run keeps the earlier output; zero comparable points exit 2; trust from
    R(f) monotonicity and a companion |dQ|, not cond."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='nport-replace-'))
        os.chmod(self.tmp, 0o755)
        shutil.copy(ROOT / 'tests' / 'fixtures' / 'ideal_coupled.s4p', self.tmp / 'r.s4p')
        (self.tmp / 'nport.json').write_text(json.dumps(dict(touchstone='r.s4p', ports=[dict(name=n) for n in 'ABCD'])))
        for f in self.tmp.iterdir():
            os.chmod(f, 0o644)
        old = self.tmp / 'spectre_default'
        old.mkdir()
        (old / 'keep.txt').write_text('earlier')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_spectre(self, code, freqs):
        script = self.tmp / 'spectre.sh'
        rows = '\\n'.join('"freq" %g\\n"a" (1 1)\\n"b" (0 0)' % f for f in freqs)
        script.write_text('#!/bin/sh\nmkdir -p psf\nprintf \'HEADER\\nVALUE\\n%s\\nEND\\n\' > psf/ac1.ac\nexit %d\n' % (rows, code))
        script.chmod(0o755)
        return script

    def run_with(self, script):
        old = dict(os.environ)
        os.environ['TFGEN_SPECTRE'] = str(script)
        os.environ.pop('TFGEN_CADENCE_ENV', None)
        try:
            return nport_checks.run(self.tmp, ('A', 'B'), [1.0], spectre=True)
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_failed_run_keeps_old(self):
        report = self.run_with(self.fake_spectre(1, [2e9]))
        self.assertIsNone(report['spectre'])
        self.assertTrue((self.tmp / 'spectre_default' / 'keep.txt').exists())

    def test_partial_psf_keeps_old(self):
        report = self.run_with(self.fake_spectre(0, [2e9]))
        self.assertIsNone(report['spectre'])
        self.assertIn('does not cover', report['spectre_skipped'])
        self.assertTrue((self.tmp / 'spectre_default' / 'keep.txt').exists())

    def test_messages_name_the_final_directory(self):
        script = self.tmp / 'spectre_ok.sh'
        script.write_text('#!/bin/sh\nmkdir -p psf\necho "S parameters are passive in file $PWD/x.s2p." > spectre.log\n'
                          'printf \'HEADER\\nVALUE\\n"freq" 1e+09\\n"a" (1 1)\\n"b" (0 0)\\nEND\\n\' > psf/ac1.ac\nexit 0\n')
        script.chmod(0o755)
        report = self.run_with(script)
        self.assertIsNotNone(report['spectre'], report.get('spectre_skipped'))
        final = str(self.tmp / 'spectre_default')
        self.assertTrue(report['spectre']['messages'])
        self.assertTrue(all(final + '/' in m and 'spectre_default.' not in m for m in report['spectre']['messages']))
        self.assertFalse((self.tmp / 'spectre_default' / 'keep.txt').exists())          # replaced after success

    def test_trust_fields(self):
        report = nport_checks.run(self.tmp, ('A', 'B'), [1.0], spectre=False, mono_band=(1.0, 2.0))
        self.assertIn('monotonic', report['r_monotonic'])
        self.assertEqual(report['r_monotonic']['cond_info']['note'], 'information only, no criterion')
        companion = nport_checks.run(self.tmp, ('A', 'B'), [1.0], spectre=False, companion=self.tmp)
        self.assertEqual(companion['companion']['max_abs_dQ'], 0.0)
        self.assertTrue(companion['companion']['ok'])

    def test_wrong_touchstone_refused(self):
        meta = json.loads((self.tmp / 'nport.json').read_text())
        meta['touchstone_sha256'] = '0' * 64
        (self.tmp / 'nport.json').write_text(json.dumps(meta))
        with self.assertRaisesRegex(ValueError, 'no Touchstone file matching'):
            nport_checks.run(self.tmp, ('A', 'B'), [1.0], spectre=False)


class PortNumericsTests(unittest.TestCase):
    """D7: S3 managed options, default for assemblies with mid-leg ports, in the solver argv."""
    setUp = _adapter_tests.EMXAdapterTests.setUp
    tearDown = _adapter_tests.EMXAdapterTests.tearDown
    config = _adapter_tests.EMXAdapterTests.config

    def test_argv(self):
        cfg = self.config(internal_region_um=1, mode_pairs=[['L1', 'L2']], edge_width={'m9': 0.5})
        job = emx_adapter.prepare_job(self.source, adapter_geometry(), cfg, self.root / 's3 job')
        argv = job['emx_argv']
        self.assertIn('--internal=*,1', argv)
        self.assertIn('--edge-width=m9,0.5', argv)
        p = next(d['solver_name'] for d in job['ports']['definitions'] if d['pin'] == 'L1')
        n = next(d['solver_name'] for d in job['ports']['definitions'] if d['pin'] == 'L2')
        self.assertIn('--mode=+%s-%s' % (p, n), argv)
        with self.assertRaises(ValueError):
            emx_adapter.prepare_job(self.source, adapter_geometry(), self.config(mode_pairs=[['L1', 'NOPE']]), self.root / 'bad job')
        for bad in (dict(internal_region_um=0), dict(edge_width={'m9': -1}), dict(mode_pairs=[['L1']])):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    emx_adapter.resolve_settings(bad)
        with self.assertRaisesRegex(ValueError, 'conflicts with managed'):
            emx_adapter.resolve_settings(dict(options_text='--internal=*,1'))

    def test_assembly_default(self):
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(interface()), TECH)
        plan = passive_top.port_numerics_plan(out)
        config = passive_top.emx_overrides(out)
        self.assertEqual(config['port_numerics'], 'S3' if plan['mid_leg'] else 'S0')
        if plan['mid_leg']:
            self.assertEqual(config['internal_region_um'], 1.0)
            self.assertEqual(config['mode_pairs'], plan['pairs'])
        self.assertEqual(plan['pairs'], sorted(plan['pairs']))                 # by pin name (hz_r11b / cb_s3)
        self.assertNotIn('internal_region_um', passive_top.emx_overrides(out, {'port_numerics': 'S0'}))
        forced = passive_top.emx_overrides(out, {'port_numerics': 'S3'})
        self.assertEqual(forced['internal_region_um'], 1.0)


class CompanionTests(unittest.TestCase):
    """Companion few-port nport: terminal + CT pins, same GDS / settings, modes dropped, registered."""
    setUp = _adapter_tests.EMXAdapterTests.setUp
    tearDown = _adapter_tests.EMXAdapterTests.tearDown
    config = _adapter_tests.EMXAdapterTests.config

    def test_prepare_companion(self):
        job = emx_adapter.prepare_job(self.source, adapter_geometry(),
                                      self.config(internal_region_um=1, mode_pairs=[['L1', 'L2']], edge_width={'m9': 0.5}),
                                      self.root / 'main job')
        gds = self.root / 'main.gds'
        gds.write_bytes(b'streamed')
        snp = self.root / 'main.s3p'
        snp.write_text('x')
        job.update(status='completed', outputs=dict(gds=str(gds), touchstone=str(snp)),
                   output_sha256=dict(gds=emx_adapter._hash(str(gds)), touchstone=emx_adapter._hash(str(snp))),
                   gds_audit=dict(sha256=emx_adapter._hash(str(gds))))
        companion = emx_adapter.prepare_companion(job, ['L1', 'L2'], self.root / 'companion')
        argv = companion['emx_argv']
        self.assertEqual(companion['ports']['signals'], ['L1', 'L2'])
        self.assertFalse([a for a in argv if a.startswith('--mode=')])
        self.assertEqual(companion['effective_settings']['mode_pairs'], [])
        self.assertEqual(job['effective_settings']['mode_pairs'], [['L1', 'L2']])
        self.assertIn('--internal=*,1', argv)
        self.assertIn('--edge-width=m9,0.5', argv)
        driven = [d for d in companion['ports']['definitions'] if d.get('driven', True) and d['pin'] in ('L1', 'L2')]
        self.assertEqual([d['solver_name'] for d in driven], ['P000', 'P001'])
        self.assertEqual(sorted(a for a in argv if a.startswith('--port=')),
                         sorted('--port=%s=%s' % (d['solver_name'], d['label']) for d in companion['ports']['definitions']))
        self.assertNotIn('TAP', [d['pin'] for d in companion['ports']['definitions']])
        self.assertEqual(argv[-len(job['frequencies_hz']):], [format(f, '.17g') for f in job['frequencies_hz']])
        self.assertEqual(companion['status'], 'exported')
        with self.assertRaises(ValueError):
            emx_adapter.prepare_companion(job, ['NOPE'], self.root / 'companion2')
        gds.write_bytes(b'other layout')
        with self.assertRaisesRegex(ValueError, 'changed since its solve'):
            emx_adapter.prepare_companion(job, ['L1'], self.root / 'companion3')

    def test_companion_pins_and_register(self):
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(interface()), TECH)
        pins = passive_top.companion_pins(out)
        taps = [p['name'] for p in out['pins'] if p.get('role') == 'tap' and p['name'] in out['em']['signals']]
        for name in taps:
            self.assertIn(name, pins)
        self.assertLessEqual(len(pins), len(out['em']['signals']))      # legs of <= 2 pins keep all
        meta = passive_top.register_companion(dict(ports=[]), dict(touchstone='c.s5p', touchstone_sha256='h', ports=[dict(name=n) for n in pins]),
                                              'companion')
        self.assertEqual(meta['companion']['ports'], pins)


if __name__ == '__main__':
    unittest.main()
