"""Spectre comparison exit codes / full coverage, trust needs a covering companion, topology-chosen companion
pins (archived hz 6-port / class_b 4-port lists), 10 nm pairing on the integer grid, cut-layer grouping of vias,
printed-precision frequencies."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import magconn
import nport_checks
import passive_top
from test_keepouts_and_magconn import _gds, rect
from test_magconn_stack_and_labels import ENGINES, MAP, STACK, poly, port

FIXTURE = ROOT / 'tests' / 'fixtures' / 'ideal_coupled.s4p'
SECOND_GHZ = 1.05925372517729          # second grid point of the fixture

# Archived port tables (final/hz/nport.json, final/cb/nport.json): name, leg, distance from the root (um).
HZ = [('OUTN__B0', 'L2', 79.3), ('OUTN__B1', 'L2', 64.86), ('OUTN__B2', 'L2', 43.78), ('OUTN__B3', 'L2', 8.3), ('OUTN__C0', 'L2', 94.4),
      ('OUTN__GM', 'L2', 125.16), ('OUTN__OUT', 'L2', 2.5), ('OUTP__B0', 'L1', 79.3), ('OUTP__B1', 'L1', 64.86), ('OUTP__B2', 'L1', 43.78),
      ('OUTP__B3', 'L1', 8.3), ('OUTP__C0', 'L1', 94.4), ('OUTP__GM', 'L1', 125.16), ('OUTP__OUT', 'L1', 2.5)]
HZ_TAIL = [('SN__AUX', 'L2', 128.98), ('SN__GM', 'L2', 153.48), ('TAIL__ISRC', 'L1', 49.745)]
CB = [('OUTN__B0', 'L2', 73.14), ('OUTN__B1', 'L2', 60.06), ('OUTN__B2', 'L2', 40.58), ('OUTN__B3', 'L2', 8.3), ('OUTN__C0', 'L2', 87.84),
      ('OUTN__GM_N', 'L2', 155.14), ('OUTN__GM_P', 'L2', 118.6), ('OUTN__OUT', 'L2', 2.5), ('OUTP__B0', 'L1', 73.14), ('OUTP__B1', 'L1', 60.06),
      ('OUTP__B2', 'L1', 40.58), ('OUTP__B3', 'L1', 8.3), ('OUTP__C0', 'L1', 87.84), ('OUTP__GM_N', 'L1', 155.14), ('OUTP__GM_P', 'L1', 118.6),
      ('OUTP__OUT', 'L1', 2.5)]


def result_of(tables):
    pins, signals = [], []
    for instance, rows, tap in tables:
        for name, leg, d in rows:
            pins.append(dict(name=name, instance=instance, leg=leg, from_root_um=d, role='signal'))
            signals.append(name)
        if tap:
            pins.append(dict(name=tap, instance=instance, leg='CTAP', from_root_um=16.0, role='tap'))
            signals.append(tap)
    instances = [dict(name=i, legs=[dict(leg='L1', layer='M9', part='legs'), dict(leg='L2', layer='M9', part='legs')]) for i, _r, _t in tables]
    return dict(em=dict(signals=signals), pins=pins, instances=instances)


class CompanionPinTests(unittest.TestCase):
    def test_archived_lists(self):
        hz = result_of([('L_TANK', HZ, 'VDD__CT'), ('L_TAIL', HZ_TAIL, None)])
        self.assertEqual(sorted(passive_top.companion_pins(hz)),
                         sorted(['OUTP__GM', 'OUTN__GM', 'VDD__CT', 'SN__AUX', 'SN__GM', 'TAIL__ISRC']))
        cb = result_of([('L_TANK', CB, None)])
        self.assertEqual(sorted(passive_top.companion_pins(cb)), sorted(['OUTP__GM_N', 'OUTN__GM_N', 'OUTP__OUT', 'OUTN__OUT']))


class PairingTests(unittest.TestCase):
    def test_exactly_10_nm(self):
        rows = [r if r[0] != 'OUTN__C0' else ('OUTN__C0', 'L2', 94.41) for r in HZ]
        plan = passive_top.port_numerics_plan(result_of([('L_TANK', rows, 'VDD__CT')]))
        self.assertIn(['OUTP__C0', 'OUTN__C0'], plan['pairs'])
        self.assertEqual(len(plan['pairs']), 7)
        rows = [r if r[0] != 'OUTN__C0' else ('OUTN__C0', 'L2', 94.415) for r in HZ]
        plan = passive_top.port_numerics_plan(result_of([('L_TANK', rows, 'VDD__CT')]))
        self.assertNotIn(['OUTP__C0', 'OUTN__C0'], plan['pairs'])


class CutLayerGroupingTests(unittest.TestCase):
    """A valid VIA1 and a VIA2 without M3 at the same coordinates: the VIA2 is dangling."""
    def test_coincident_cuts(self):
        mapping = dict(MAP)
        mapping.update({('M1', 'drawing'): (101, 0), ('M2', 'drawing'): (104, 0), ('M3', 'drawing'): (107, 0), ('M1', 'pin'): (151, 0),
                        ('VIA1', 'drawing'): (130, 0), ('VIA2', 'drawing'): (132, 0)})
        geometry = dict(polygons=[poly('P', rect(0, 0, 4, 4), layer='M1'), poly('P', rect(0, 0, 4, 4), layer='M2')], vias=[],
                        ports=[port('A', 'P', [[0, 0], [1, 1]], layer='M1')])
        cut = rect(1.8, 1.8, 2.2, 2.2)
        cells = dict(TOP=dict(polys=[(101, 0, rect(0, 0, 4, 4)), (104, 0, rect(0, 0, 4, 4)), (130, 0, cut), (132, 0, cut)],
                              texts=[(151, 0, 'A', (0.5, 0.5))]))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'c.gds'
            path.write_bytes(_gds(cells))
            spec = magconn.gds_spec(geometry, mapping, STACK)
            for method in ENGINES:
                with self.subTest(method=method):
                    report = magconn.check_gds(path, spec, method=method, top='TOP')
                    self.assertEqual(report['dangling_count'], 1, report['dangling_vias'])
                    self.assertEqual(report['dangling_vias'][0]['cut_layer'], [132, 0])
                    self.assertFalse(report['ok'])


class NportChecksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='nport-pairing-'))
        os.chmod(self.tmp, 0o755)
        shutil.copy(FIXTURE, self.tmp / 'r.s4p')
        (self.tmp / 'nport.json').write_text(json.dumps(dict(touchstone='r.s4p', ports=[dict(name=n) for n in 'ABCD'])))
        for f in self.tmp.iterdir():
            os.chmod(f, 0o644)
        (self.tmp / 'spectre_default').mkdir()
        (self.tmp / 'spectre_default' / 'keep.txt').write_text('earlier')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake(self, code, freqs):
        script = self.tmp / ('spectre_%d_%d.sh' % (code, len(freqs)))
        rows = '\\n'.join('"freq" %.15g\\n"a" (1 1)\\n"b" (0 0)' % f for f in freqs)
        script.write_text('#!/bin/sh\nmkdir -p psf\nprintf \'HEADER\\nVALUE\\n%s\\nEND\\n\' > psf/ac1.ac\nexit %d\n' % (rows, code))
        script.chmod(0o755)
        return script

    def cli(self, *args, spectre=None):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        env.pop('TFGEN_CADENCE_ENV', None)
        if spectre:
            env['TFGEN_SPECTRE'] = str(spectre)
        return subprocess.run([sys.executable, '-B', str(ROOT / 'nport_checks.py'), str(self.tmp), '--pair', 'A', 'B'] + list(args),
                              capture_output=True, text=True, env=env)

    def test_requested_spectre_without_result_exits_2(self):
        for code in (0, 1):
            with self.subTest(code=code):
                done = self.cli('--band', '1', spectre=self.fake(code, [2e9]))
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertTrue((self.tmp / 'spectre_default' / 'keep.txt').exists())

    def test_partial_coverage_does_not_replace(self):
        done = self.cli('--band', '1', str(SECOND_GHZ), spectre=self.fake(0, [1e9]))
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertTrue((self.tmp / 'spectre_default' / 'keep.txt').exists())

    def test_trust_states(self):
        done = self.cli('--band', '1', '--no-spectre')
        self.assertEqual(done.returncode, 3, done.stdout)                     # unverified: no companion
        self.assertIn('unverified (no companion)', done.stdout)
        report = nport_checks.run(self.tmp, ('A', 'B'), [1.0, SECOND_GHZ], spectre=False, companion=self.tmp)
        self.assertEqual(report['trust'], 'trusted')
        partial = self.tmp / 'partial'
        partial.mkdir()
        lines = [l for l in FIXTURE.read_text().splitlines() if not l.strip() or l.startswith(('!', '#')) or l.startswith('1000000000 ')]
        (partial / 'r.s4p').write_text('\n'.join(lines) + '\n')
        (partial / 'nport.json').write_text(json.dumps(dict(touchstone='r.s4p', ports=[dict(name=n) for n in 'ABCD'])))
        report = nport_checks.run(self.tmp, ('A', 'B'), [1.0, SECOND_GHZ], spectre=False, companion=partial)
        self.assertEqual(report['trust'], 'untrusted')
        self.assertEqual(report['companion']['uncovered_ghz'], [round(SECOND_GHZ, 4)])

    def test_printed_precision_frequencies(self):
        text = FIXTURE.read_text().splitlines()
        rows = [l for l in text if l and not l.startswith(('!', '#'))]
        first = rows[0].split()
        first[0] = '1234567890.1'
        (self.tmp / 'r.s4p').write_text('# Hz S RI R 50\n' + ' '.join(first) + '\n')
        (self.tmp / 'nport.json').write_text(json.dumps(dict(touchstone='r.s4p', ports=[dict(name=n) for n in 'ABCD'],
                                                             frequencies_hz=[1234567890.123])))
        meta, names, snp, net = nport_checks.load(self.tmp)
        self.assertEqual(len(net['rows']), 1)
        (self.tmp / 'nport.json').write_text(json.dumps(dict(touchstone='r.s4p', ports=[dict(name=n) for n in 'ABCD'],
                                                             frequencies_hz=[1.3e9])))
        with self.assertRaises(ValueError):
            nport_checks.load(self.tmp)


if __name__ == '__main__':
    unittest.main()
