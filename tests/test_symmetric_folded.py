"""Differential inductor where the straight X has no room: folded underpass, wide pads, centre tap (generic stacks)."""
import copy
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import geometry
from passive_symmetric import generate_differential
from test_symmetric_inductor import profile, select

OFF = dict(pgs_enabled=False, ring_enabled=False, terminal_gap=8)


class FoldedInductorTest(unittest.TestCase):
    def draw(self, tech, **p):
        return generate_differential(dict(OFF, **p), select(tech), tech)

    def check(self, result, turns):
        self.assertTrue(result['ok'], result['errors'])
        m = result['geometry']['metrics']
        self.assertEqual(m['winding_components'], {'L': 1})
        self.assertTrue(m['symmetric_arm_lengths_equal'])
        self.assertEqual(m['crossover_count'], turns - 1)
        self.assertFalse({w['code'] for w in result['warnings']} & {'same_net_spacing', 'metal_spacing'}, result['warnings'])
        return m

    def test_wide_range_of_sizes_can_be_drawn(self):
        for name in ('generic_a', 'generic_b', 'generic_c', 'generic_d'):
            tech = profile(name)
            for diameter in (30, 50, 120):
                for width in (2, 4, 8):
                    for spacing in (3, 15, 30):
                        for turns in (2, 3, 4):
                            with self.subTest(tech=name, d=diameter, w=width, s=spacing, n=turns):
                                m = self.check(self.draw(tech, inner_diameter=diameter, width=width, spacing=spacing,
                                                         turns=turns, center_tap=turns != 3), turns)
                                if 'crossover_plan' in m:
                                    self.assertEqual(len(m['crossover_plan']), turns - 1)

    def test_a_design_with_room_keeps_the_straight_crossover(self):
        tech = profile('generic_d')
        m = self.check(self.draw(tech, inner_diameter=160, width=8, spacing=4, turns=3), 3)
        self.assertNotIn('crossover_plan', m)

    def test_taps_shields_and_many_turns(self):
        tech = profile('generic_a')
        for lead in ('auto', 'routed', 'lateral', 'none'):
            for turns in (1, 2, 5, 8):
                with self.subTest(lead=lead, turns=turns):
                    extent = 20 + turns * 16
                    self.check(generate_differential(dict(inner_diameter=36, width=6, spacing=10, turns=turns, center_tap=True,
                        terminal_gap=8, tap_lead=lead, pgs_extent=extent + 10, ring_extent=extent + 30, ring_width=8),
                        select(tech), tech), turns)

    def test_pad_wider_than_the_wire(self):
        # A long enclosure makes the landing 1.5 um wider than the wire: centred, or moved off a close neighbour.
        tech = copy.deepcopy(profile('generic_a'))
        layers = select(tech)
        for via in tech['vias']:
            if layers['body'] in (via['lower'], via['upper']):
                side = 'upper_enclosure' if via['upper'] == layers['body'] else 'lower_enclosure'
                via[side] = [(5.4 - via['cut_size'][0]) / 2] * 2
        for spacing in (3, 6):
            with self.subTest(spacing=spacing):
                result = self.draw(tech, inner_diameter=80, width=4, spacing=spacing, turns=2, center_tap=True)
                m = self.check(result, 2)
                record = m['crossover_plan'][0]
                self.assertIn('wide_pad', record['mode'])
                for poly in result['geometry']['polygons']:
                    if poly.get('landing') and poly['layer'] == layers['body']:
                        self.assertGreater(min(geometry._bbox(poly['points'])[2] - geometry._bbox(poly['points'])[0],
                                               geometry._bbox(poly['points'])[3] - geometry._bbox(poly['points'])[1]), 5)
        tight = self.draw(tech, inner_diameter=80, width=4, spacing=1.6, turns=2, center_tap=False)
        self.assertTrue(tight['ok'], tight['errors'])          # both pads move to their free side

    def test_errors_name_the_missing_amount_and_the_remedy(self):
        tech = profile('generic_a')
        narrow = self.draw(tech, inner_diameter=100, width=.2, spacing=3, turns=2)
        message = next(e['message'] for e in narrow['errors'] if e['code'] == 'via_width')
        self.assertIn('increase width to at least', message)
        cramped = self.draw(tech, inner_diameter=30, width=90, spacing=3, turns=3, rule_policy='warn')
        self.assertFalse(cramped['ok'])
        error = next(e for e in cramped['errors'] if e['code'] in ('crossover_room', 'leg_gap_infeasible'))
        if error['code'] == 'crossover_room':
            least = float(error['message'].split('inner_diameter to at least ')[1].split()[0])
            again = self.draw(tech, inner_diameter=least, width=90, spacing=3, turns=3, rule_policy='warn')
            self.assertNotIn('crossover_room', {e['code'] for e in again['errors']})


if __name__ == '__main__':
    unittest.main()
