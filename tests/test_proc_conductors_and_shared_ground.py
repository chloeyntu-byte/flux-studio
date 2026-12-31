"""proc conductors (PO/CO), shared-ground whitelist only from the assembly declaration (fingerprinted, no
driven ports, no config path), nport_checks robustness, Leg Pins save, per-merge warnings, unknown TEXT LPPs."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import emx_adapter
import flux_api
import interface_v1
import magconn
import nport_checks
import passive_top
from test_interface_v1 import TECH, fake_nport, interface
from test_keepouts_and_magconn import _gds, rect
from test_magconn_stack_and_labels import ENGINES, MAP, STACK, TWO, TWO_CELLS, poly, port

PROC = """define po = L157T0
define m1 = L161T0
define m9 = L169T2
define via1 = L181T0
define cont=count(L160T0)
define psub=L11T0*L12T0
layer 1 1
conductor 0.1 15.3 ohms/sq po
conductor 0.18 3e7 m1
conductor 3.4 5e7 m9
via po m1 20 ohms/via cont*po
via psub m1 26 ohms/via cont*psub
"""


def run_check(geometry, cells, method, proc=None, mapping=None, shared=None):
    if mapping is None:
        mapping = dict(MAP)
        mapping.update({('PO', 'drawing'): (157, 0), ('CO', 'drawing'): (160, 0), ('M1', 'drawing'): (161, 0), ('M1', 'pin'): (171, 0)})
    with tempfile.TemporaryDirectory(prefix='magconn-') as tmp:
        os.chmod(tmp, 0o755)
        proc_path = None
        if proc:
            proc_path = Path(tmp) / 'stack.proc'
            proc_path.write_text(proc)
            os.chmod(proc_path, 0o644)
        spec = magconn.gds_spec(geometry, mapping, STACK, shared, proc=proc_path)
        path = Path(tmp) / 'case.gds'
        path.write_bytes(_gds(cells))
        os.chmod(path, 0o644)
        return magconn.check_gds(path, spec, method=method, top='TOP')


class ProcConductorTests(unittest.TestCase):
    """P1: PO (157/0) is a proc conductor joined to M1 by CO (160/0): a PO/CO bridge between P and S is a short."""
    def test_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'x.proc'
            path.write_text(PROC)
            stack = magconn.proc_stack(path)
        self.assertEqual(stack['conductors']['po'], [[157, 0]])
        self.assertIn(dict(lower='po', upper='m1', cuts=[[160, 0]]), stack['vias'])

    def test_po_co_bridge(self):
        geometry = dict(polygons=[poly('P', rect(0, 0, 10, 2), layer='M1'), poly('S', rect(0, 5, 10, 7), layer='M1')], vias=[],
                        ports=[port('A', 'P', [[0, 0], [2, 2]], layer='M1'), port('B', 'S', [[0, 5], [2, 7]], layer='M1')])
        cells = dict(TOP=dict(polys=[(161, 0, rect(0, 0, 10, 2)), (161, 0, rect(0, 5, 10, 7)), (157, 0, rect(4, 0.5, 6, 6.5)),
                                     (160, 0, rect(4.9, 0.9, 5.1, 1.1)), (160, 0, rect(4.9, 5.9, 5.1, 6.1))],
                              texts=[(171, 0, 'A', (1, 1)), (171, 0, 'B', (1, 6))]))
        for method in ENGINES:
            with self.subTest(method=method):
                report = run_check(geometry, cells, method, proc=PROC)
                self.assertIn('short: P + S are one conductor', report['problems'])
                self.assertIn('proc', report['stack_source'])
                self.assertEqual(report['ignored_lpps'], [])


class ProcReReadTests(unittest.TestCase):
    """A spec read back from a job file cannot drop proc conductors or vias: check_gds re-reads the proc."""
    def test_tampered_spec(self):
        geometry = dict(polygons=[poly('P', rect(0, 0, 10, 2), layer='M1'), poly('S', rect(0, 5, 10, 7), layer='M1')], vias=[],
                        ports=[port('A', 'P', [[0, 0], [2, 2]], layer='M1'), port('B', 'S', [[0, 5], [2, 7]], layer='M1')])
        cells = dict(TOP=dict(polys=[(161, 0, rect(0, 0, 10, 2)), (161, 0, rect(0, 5, 10, 7)), (157, 0, rect(4, 0.5, 6, 6.5)),
                                     (160, 0, rect(4.9, 0.9, 5.1, 1.1)), (160, 0, rect(4.9, 5.9, 5.1, 6.1))],
                              texts=[(171, 0, 'A', (1, 1)), (171, 0, 'B', (1, 6))]))
        mapping = dict(MAP)
        mapping.update({('PO', 'drawing'): (157, 0), ('CO', 'drawing'): (160, 0), ('M1', 'drawing'): (161, 0), ('M1', 'pin'): (171, 0)})
        with tempfile.TemporaryDirectory(prefix='magconn-') as tmp:
            proc = Path(tmp) / 'stack.proc'
            proc.write_text(PROC)
            spec = magconn.gds_spec(geometry, mapping, STACK, proc=proc)
            spec['metals'] = {k: v for k, v in spec['metals'].items() if not k.startswith('proc:')}
            spec['cuts'] = [c for c in spec['cuts'] if not c['layer'].startswith('proc:')]
            path = Path(tmp) / 'case.gds'
            path.write_bytes(_gds(cells))
            for method in ENGINES:
                with self.subTest(method=method):
                    report = magconn.check_gds(path, spec, method=method, top='TOP')
                    self.assertIn('short: P + S are one conductor', report['problems'])


class SharedDeclarationTests(unittest.TestCase):
    """P2-2/3: only options.shared_ground_conductors, bound into the EM geometry and fingerprint; no config path;
    no driven ports."""
    def test_config_path_rejected(self):
        with self.assertRaisesRegex(ValueError, 'shared_conductors cannot be set'):
            emx_adapter.prepare_job({}, {}, {'shared_conductors': [['A', 'B']]}, '/nonexistent')

    def test_driven_port_refused(self):
        geometry = dict(polygons=[poly('PGS_GND', rect(0, 0, 2, 2), part='pgs'), poly('VDD', rect(5, 0, 7, 2), part='ring')],
                        ports=[dict(name='PGS_GND', net='PGS_GND', layer='M9', kind='signal', role='pgs', bbox=[[0, 0], [1, 1]])])
        with self.assertRaisesRegex(ValueError, 'driven'):
            magconn.validate_shared([['PGS_GND', 'VDD']], geometry)
        geometry['ports'][0]['kind'] = 'ground'
        self.assertEqual(magconn.validate_shared([['PGS_GND', 'VDD']], geometry), [['PGS_GND', 'VDD']])

    def test_malformed_options_do_not_crash(self):
        design = dict(model='differential_inductor', parameters=dict(turns=2, pgs_enabled=False, ring_enabled=False))
        for value in ([[{}]], [[[]]], [['x', {}]], ['PS'], [['A']]):
            with self.subTest(value=value):
                out = flux_api.generate_assembly(dict(options=dict(shared_ground_conductors=value),
                                                      instances=[dict(name='COIL', design=design)]), TECH)
                self.assertFalse(out['ok'])
                self.assertIn('assembly_option', [e['code'] for e in out['errors']])

    def test_bound_to_em_geometry_and_fingerprint(self):
        iface = interface()
        iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(iface)
        asm = interface_v1.assembly_from_interface(iface)
        # a second (VDD, AP) ring so that two ground nets exist
        asm['rings'].append(dict(width=10, layer='AP', pin='VDD_RING', outer=[[-200.0, -290.0], [200.0, 410.0]], role='vdd_ac_ground'))
        base = flux_api.generate_assembly(asm, TECH)
        self.assertTrue(base['ok'], base['errors'])
        grounds = sorted({p['net'] for p in base['em']['geometry']['polygons'] if p.get('part') == 'ring'})
        self.assertGreaterEqual(len(grounds), 2, grounds)
        if len(grounds) < 2:
            self.skipTest('fixture has fewer than two ring nets')
        declared = copy.deepcopy(asm)
        declared.setdefault('options', {})['shared_ground_conductors'] = [grounds[:2]]
        out = flux_api.generate_assembly(declared, TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(passive_top.em_shared(out['em']), [sorted(grounds[:2])])
        self.assertNotEqual(out['em_fingerprint'], base['em_fingerprint'])
        self.assertNotEqual(out['assembly_inputs_hash'], base['assembly_inputs_hash'])
        self.assertNotEqual(passive_top.raw_digest(out['em']['geometry']), passive_top.raw_digest(base['em']['geometry']))
        # A result field is no source: tampering with it changes nothing the job or fingerprint uses.
        tampered = copy.deepcopy(base)
        tampered['em']['shared_conductors'] = [grounds[:2]]
        self.assertEqual(passive_top.result_fingerprint(tampered), base['em_fingerprint'])
        # An nport solved with the declaration is not current for the assembly without it.
        nport = fake_nport(out, touchstone='declared.s7p')
        self.assertNotEqual(nport['inputs_fingerprint'], base['em_fingerprint'])
        with self.assertRaises(ValueError):
            interface_v1.write_passive(iface, base, nport)
        # Tampering the EM geometry's list without the declaration is refused by prepare_emx's own derivation.
        forged = copy.deepcopy(base)
        forged['em']['geometry']['metrics']['shared_conductors'] = [sorted(grounds[:2])]
        declared_again = magconn.validate_shared(copy.deepcopy((forged.get('options') or {}).get('shared_ground_conductors') or []),
                                                 forged['em']['geometry'])
        self.assertNotEqual(declared_again, passive_top.em_shared(forged['em']))


class NportChecksRobustnessTests(unittest.TestCase):
    """P2-4: relative DIR, off-grid request (exit 2), singular samples skipped, earlier output kept."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='nport-robust-'))
        os.chmod(self.tmp, 0o755)
        (self.tmp / 'case').mkdir()
        os.chmod(self.tmp / 'case', 0o755)
        shutil.copy(ROOT / 'tests' / 'fixtures' / 'ideal_coupled.s4p', self.tmp / 'case' / 'r.s4p')
        meta = dict(touchstone='r.s4p', ports=[dict(name=n) for n in 'ABCD'])
        (self.tmp / 'case' / 'nport.json').write_text(json.dumps(meta))
        for f in (self.tmp / 'case').iterdir():
            os.chmod(f, 0o644)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *args):
        return subprocess.run([sys.executable, '-B', str(ROOT / 'nport_checks.py')] + list(args), cwd=str(self.tmp),
                              capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))

    def test_relative_dir_and_old_output_kept(self):
        marker = self.tmp / 'case' / 'spectre_default'
        marker.mkdir()
        (marker / 'keep.txt').write_text('earlier run')
        done = self.cli('case', '--pair', 'A', 'B', '--band', '1', '--no-spectre')
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)      # trust unverified: no companion
        self.assertTrue((marker / 'keep.txt').exists())
        report = json.loads((self.tmp / 'case' / 'nport_checks.json').read_text())
        self.assertTrue(Path(report['nport']).is_absolute())

    def test_off_grid_fails(self):
        done = self.cli('case', '--pair', 'A', 'B', '--band', '8.123456', '--no-spectre')
        self.assertEqual(done.returncode, 2)
        self.assertIn('no requested band frequency', done.stdout)
        self.assertTrue((self.tmp / 'case' / 'nport_checks.json').exists())     # passivity written anyway

    def test_singular_sample(self):
        lines = ['# Hz S RI R 50'] + ['%g %s' % (f, ' '.join('1 0' if i == j else '0 0' for i in range(4) for j in range(4)))
                                      for f in (1e9, 2e9)]
        (self.tmp / 'case' / 'r.s4p').write_text('\n'.join(lines) + '\n')
        report = nport_checks.run(self.tmp / 'case', ('A', 'B'), [1.0, 2.0], ground=[], spectre=False)
        self.assertEqual(report['passivity']['violations'], 0)
        self.assertEqual(report['singular_ghz'], [1.0, 2.0])
        self.assertTrue(report['errors'])
        self.assertTrue((self.tmp / 'case' / 'nport_checks.json').exists())


class LegPinSaveTests(unittest.TestCase):
    """P2-5: an untouched absolute pin that coincides with the default keeps from_root_um and contact."""
    def test_same_stored(self):
        import app
        default = [dict(name='L1', ratio=0.0, length=5.0)]
        absolute = dict(name='L1', length=5.0, from_root_um=82.655, contact='bottom')
        shown = dict(name='L1', ratio=0.0, length=5.0, _source=copy.deepcopy(absolute), _shown=dict(name='L1', ratio=0.0, length=5.0))
        rows = [app.stored_pin(shown)]
        self.assertEqual(rows, [absolute])
        self.assertFalse(app.same_stored(rows, default))
        self.assertTrue(app.same_stored([dict(name='L1', ratio=1e-12, length=5.0)], default))
        self.assertFalse(app.same_stored([dict(name='L1', ratio=0.0, length=5.0, contact='bottom')], default))


class ReportDetailTests(unittest.TestCase):
    """Low: one warning per shared merge; unknown TEXT-only LPPs listed."""
    def test_two_merges_two_warnings(self):
        geometry = dict(polygons=[poly('P', rect(0, 0, 4, 2)), poly('G', rect(-20, -20, -18, 20), part='ring'),
                                  poly('V', rect(18, -20, 20, 20), part='ring'), poly('G', rect(-20, 30, -18, 40), part='ring'),
                                  poly('V', rect(18, 30, 20, 40), part='ring')], vias=[],
                        ports=[port('A', 'P', [[0, 0], [2, 2]])])
        geometry['polygons'] += [poly('G', rect(-18, 18, 18, 20), part='ring'), poly('G', rect(-18, 38, 18, 40), part='ring')]
        report = magconn.check_geometry(geometry, shared=[['G', 'V']])
        self.assertEqual(len([w for w in report['warnings'] if 'declared shared' in w]), 2, report['warnings'])

    def test_unknown_text_lpp(self):
        cells = copy.deepcopy(TWO_CELLS)
        cells['TOP']['texts'].append((199, 0, 'NOTE', (5, 3)))
        for method in ENGINES:
            with self.subTest(method=method):
                report = run_check(TWO, cells, method, mapping=MAP)
                self.assertIn([199, 0], report['unknown_lpps'])


if __name__ == '__main__':
    unittest.main()
