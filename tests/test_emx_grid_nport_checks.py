"""Default assembly EMX grid and the nport deliverable checks (nport_checks)."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import nport_checks
import passive_top

G = 1e9
FIXTURE = ROOT / 'tests' / 'fixtures' / 'ideal_coupled.s4p'


class DefaultGridTests(unittest.TestCase):
    def test_grid(self):
        f = list(passive_top.EMX_FREQUENCIES_HZ)
        self.assertEqual(f[0], 0.0)
        self.assertEqual([x for x in f if 0 < x <= 30 * G], [k * 0.5 * G for k in range(1, 61)])
        self.assertEqual([x for x in f if 30 * G < x <= 60 * G], [k * G for k in range(31, 61)])
        self.assertEqual([x for x in f if x > 60 * G], [k * 5 * G for k in range(13, 21)])
        self.assertEqual(f[-1], 100 * G)
        self.assertEqual(f, sorted(set(f)))
        self.assertLessEqual(len(f), 256)                     # emx_adapter limit

    def test_extra_points(self):
        f = passive_top.emx_frequencies([7.47 * G, 8.3 * G, 11.7 * G, 9 * G])
        self.assertEqual(f, sorted(set(f)))
        for x in (7.47e9, 8.3e9, 11.7e9):
            self.assertIn(x, f)
        self.assertEqual(f.count(9 * G), 1)

    def test_exact_harmonic_grid_uses_measured_limit_as_its_last_point(self):
        carrier = 15_241_238_711
        upper = 7 * carrier
        grid = passive_top.emx_frequencies([carrier], f_max_hz=carrier, exact_limit=True)
        self.assertEqual(grid[-1], upper)
        self.assertIn(carrier, grid)
        self.assertEqual(grid[-2], 105 * G)
        self.assertEqual(passive_top.emx_frequencies(f_max_hz=carrier)[-1], 110 * G)
        low_grid = passive_top.emx_frequencies(f_max_hz=2.15 * G, harmonics=5, exact_limit=True)
        self.assertEqual(low_grid[-2:], [10.5 * G, 10.75 * G])
        low_grid = passive_top.emx_frequencies(f_max_hz=2.4 * G, harmonics=3, exact_limit=True)
        self.assertEqual(low_grid[-2:], [7 * G, 7.2 * G])
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            passive_top.emx_frequencies([110 * G], f_max_hz=carrier, exact_limit=True)

    def test_overrides(self):
        import flux_api
        tech = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_a.json').read_text())
        design = dict(model='differential_inductor', parameters=dict(turns=2, pgs_enabled=False, ring_enabled=False))
        result = flux_api.generate_assembly(dict(instances=[dict(name='COIL', design=design)]), tech)
        self.assertTrue(result['ok'], result['errors'])
        config = passive_top.emx_overrides(result, {'extra_frequencies_hz': [7.47 * G]})
        self.assertIn(7.47 * G, config['frequencies_hz'])
        self.assertIn(100 * G, config['frequencies_hz'])
        self.assertNotIn('extra_frequencies_hz', config)
        self.assertEqual(passive_top.emx_overrides(result)['frequencies_hz'], list(passive_top.EMX_FREQUENCIES_HZ))
        own = passive_top.emx_overrides(result, {'frequencies_hz': [1 * G, 2 * G], 'extra_frequencies_hz': [1.5 * G]})
        self.assertEqual(own['frequencies_hz'], [1 * G, 1.5 * G, 2 * G])


class NportChecksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='nport-checks-'))
        os.chmod(self.tmp, 0o755)
        shutil.copy(FIXTURE, self.tmp / 'r.s4p')
        os.chmod(self.tmp / 'r.s4p', 0o644)
        meta = dict(touchstone=str(self.tmp / 'r.s4p'),
                    ports=[dict(name='A'), dict(name='B'), dict(name='C', leg='CTAP'), dict(name='D')])
        (self.tmp / 'nport.json').write_text(json.dumps(meta))
        os.chmod(self.tmp / 'nport.json', 0o644)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_passive_fixture_without_spectre(self):
        report = nport_checks.run(self.tmp, ('A', 'B'), [1.0], spectre=False)
        self.assertEqual(report['passivity']['violations'], 0)
        self.assertEqual(report['ground'], ['C'])                      # the CT is AC-grounded by default
        self.assertIsNone(report['spectre'])
        self.assertIn('not requested', report['spectre_skipped'])
        self.assertTrue((self.tmp / 'nport_checks.md').read_text().startswith('# nport checks'))
        self.assertIn(1.0, report['direct'])

    def test_active_network_flagged(self):
        net = dict(rows=[dict(frequency_hz=1e9, s=(1.2 * np.eye(2)).tolist())], reference_ohms=50.0)
        self.assertEqual(nport_checks.passivity(net)['violations'], 1)

    def test_nonpassive_companion_cannot_validate_identical_pair_q(self):
        main = dict(rows=[dict(frequency_hz=G, s=np.diag([.4 + .1j, .4 + .1j, 0]).tolist())],
                    reference_ohms=50.0)
        companion = dict(rows=[dict(frequency_hz=G, s=np.diag([.4 + .1j, .4 + .1j, 1.2]).tolist())],
                         reference_ohms=50.0)
        pair = ('A', 'B')
        names = [*pair, 'C']
        reference, _, _ = nport_checks.direct_q(main, names, pair, [], [1.0])
        with patch.object(nport_checks, 'load', return_value=({}, names, 'companion.s3p', companion)):
            report = nport_checks.companion_dq(self.tmp, pair, [], [1.0], reference, .03)
        self.assertEqual(report['max_abs_dQ'], 0)
        self.assertEqual(report['passivity']['violations'], 1)
        self.assertFalse(report['ok'])

    def test_companion_passivity_is_required_even_when_q_matches(self):
        companion = self.tmp / 'companion'
        companion.mkdir()
        meta, names, snp, net = nport_checks.load(self.tmp)
        (companion / 'nport.json').write_text(json.dumps(meta))
        rows = [*net['rows'], dict(frequency_hz=60e9, s=(1.2 * np.eye(len(names))).tolist())]
        active = dict(net, rows=rows)
        with patch.object(nport_checks, 'load', side_effect=[(meta, names, snp, net), (meta, names, snp, active)]):
            report = nport_checks.run(self.tmp, ('A', 'B'), [1.0], spectre=False, companion=companion)
        self.assertEqual(report['passivity']['violations'], 0)
        self.assertEqual(report['companion']['max_abs_dQ'], 0)
        self.assertEqual(report['companion']['passivity']['violations'], 1)
        self.assertFalse(report['trusted'])

    def test_spectre_unavailable_is_reported(self):
        old = dict(os.environ)
        os.environ['TFGEN_SPECTRE'] = str(self.tmp / 'no-spectre')
        try:
            report = nport_checks.run(self.tmp, ('A', 'B'), [1.0], spectre=True)
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertIsNone(report['spectre'])
        self.assertIn('skipped', report['spectre_skipped'])


if __name__ == '__main__':
    unittest.main()
