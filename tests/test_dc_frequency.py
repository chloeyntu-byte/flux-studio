"""0 Hz (DC) as an extra EMX frequency: accepted, parsed, and L/Q/k left undefined there."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import emx_adapter
import emx_campaign
import emx_page
import emx_search


def touchstone(path, rows):
    lines = ['! test', '# Hz S RI R 50']
    for freq, s11, s21 in rows:
        lines.append('%s %r %r %r %r %r %r %r %r' % (freq, s11.real, s11.imag, s21.real, s21.imag, s21.real, s21.imag, s11.real, s11.imag))
    Path(path).write_text('\n'.join(lines) + '\n')


class DCFrequencyTests(unittest.TestCase):
    def test_page_list_accepts_zero_but_not_only_zero_or_negative(self):
        self.assertEqual(emx_page.frequency_list('0 1e9 2e9', '', 'list', ''), [0.0, 1e9, 2e9])
        for bad in ('0', '-1 1e9'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                emx_page.frequency_list(bad, '', 'list', '')

    def test_touchstone_with_a_dc_row_and_summary_leaves_l_q_undefined_at_dc(self):
        with tempfile.TemporaryDirectory() as tmp:
            snp = Path(tmp) / 'r.s2p'
            # A series inductor-like two-port: small R at DC, reactive at 1 GHz.
            touchstone(snp, [(0, complex(0.01, 0), complex(0.99, 0)), (1e9, complex(0.05, 0.3), complex(0.9, -0.3))])
            network = emx_adapter.read_touchstone(snp, 2, [0.0, 1e9])
            self.assertEqual([row['frequency_hz'] for row in network['rows']], [0.0, 1e9])
            ports = dict(signals=['L1', 'L2'], grounds=[], protocol='fixed_ground_pins',
                         terminals=[dict(name='L1', winding='L', endpoint='positive'), dict(name='L2', winding='L', endpoint='negative')])
            specs = emx_search.metric_specs([dict(metric='L', pins=['L1', 'L2'])], [])
            summary = emx_adapter.summarize_network(network, ports, specs)
            dc, ac = summary['samples']
            self.assertTrue(dc['dc'])
            self.assertEqual(dc['windings'], {})          # no open-circuit Z at DC
            self.assertIsNone(dc['pin_metrics']['L[L1,L2]'])
            self.assertIsNotNone(ac['windings']['L']['inductance_h'])
            rows = emx_campaign._metrics(summary)
            self.assertNotIn('L', rows[0])
            self.assertIn('L', rows[1])
