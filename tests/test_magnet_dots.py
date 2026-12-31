"""Dotted terminals from a solved network: the bundled ideal coupled pair, in both winding orders."""
import sys
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import interface_v1

FIXTURE = str(ROOT / 'tests' / 'fixtures' / 'ideal_coupled.s4p')


def nport(primary, secondary, names=('OUTP__GM', 'LP__GM', 'OUTN__GM', 'LN__GM')):
    return dict(touchstone=FIXTURE, ports=[dict(name=n) for n in names], grounds=[], ground_protocol='fixed_ground_pins',
                q_pairs=[dict(magnet='L_XFMR', winding='primary', pair=list(primary), ground=[]),
                         dict(magnet='L_XFMR', winding='secondary', pair=list(secondary), ground=[])])


class MagnetDots(unittest.TestCase):
    def nets(self, row):
        self.assertGreater(row['k'], 0)
        return [(w['dot_net'], w['end_net']) for w in row['windings']], [(w['dot'], w['end']) for w in row['windings']]

    def test_the_dot_follows_the_metal_not_the_terminal_number(self):
        one, = interface_v1.magnet_dots(nport(('OUTP__GM', 'LP__GM'), ('OUTN__GM', 'LN__GM')), 1e10)
        two, = interface_v1.magnet_dots(nport(('OUTP__GM', 'LP__GM'), ('LN__GM', 'OUTN__GM')), 1e10)
        (nets, ends), (nets2, ends2) = self.nets(one), self.nets(two)
        self.assertEqual(nets, nets2)                       # the same nets are dotted
        self.assertNotEqual(ends[1], ends2[1])              # under the other terminal number
        self.assertAlmostEqual(one['k'], two['k'])

    def test_tap_lead_does_not_turn_a_plain_winding_round(self):
        data = nport(('A', 'B'), ('C', 'D'))
        data['q_pairs'] = [dict(magnet='L_TANK', winding='inductor', pair=['OUTP__GM', 'OUTN__GM'], ground=['VDD__CT'])]
        for k, dots in ((.3, [('P', 'CT'), ('CT', 'N')]), (-.06, [('P', 'CT'), ('CT', 'N')]), (-.75, [('P', 'CT'), ('N', 'CT')])):
            key = 'k[OUTP__GM,VDD__CT,VDD__CT,OUTN__GM]'
            with mock.patch.object(interface_v1.passive_top, 'pair_metrics', return_value={1e10: {key: k}}):
                row, = interface_v1.magnet_dots(data, 1e10)
            self.assertEqual(([(w['dot'], w['end']) for w in row['windings']], row['k_measured'], row['k']), (dots, k, abs(k)))

    def test_single_winding_and_unreadable_network(self):
        data = nport(('OUTP__GM', 'LP__GM'), ('OUTN__GM', 'LN__GM'))
        self.assertIn('error', interface_v1.magnet_dots(dict(data, touchstone='/no/such/file.s4p'), 1e10)[0])
        data['q_pairs'] = [dict(magnet='L_TANK', winding='inductor', pair=['OUTP__GM', 'LP__GM'], ground=[])]
        self.assertEqual(interface_v1.magnet_dots(data, 1e10), [])


if __name__ == '__main__':
    unittest.main()
