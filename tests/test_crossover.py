"""crossover.py: frames, rings, landings, windows (generic technologies)."""
import json
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import crossover
import crossover_cases as cases
import geometry

NAMES = ('generic_a', 'generic_b', 'generic_c', 'generic_d')


def profile(name):
    return json.loads((ROOT / 'tests' / 'fixtures' / (name + '.json')).read_text())


def select(tech):
    m = sorted(tech['layers'], key=lambda rule: rule['order'])
    return dict(body=m[-2]['name'], crossing=m[-3]['name'], tap=m[-4]['name'])


class Setup(unittest.TestCase):
    def setUp(self):
        self.tech = profile('generic_a')
        self.layers = select(self.tech)
        self.builder = geometry.GeometryBuilder({}, self.layers, self.tech)
        self.grid = self.builder.grid

    def pads(self, width):
        return crossover.Pads(self.builder, self.layers['body'], self.layers['crossing'], width)


class FrameAndRing(Setup):
    def test_frames_invert(self):
        for axis in ('top', 'bottom', 'left', 'right'):
            for mirror in (1, -1):
                frame = crossover.Frame(axis, mirror)
                self.assertEqual(frame.local(frame.world([[3., 7.], [-2., 5.]])), [[3., 7.], [-2., 5.]])
                self.assertEqual(frame.local_box(frame.box([1., 2., 3., 5.])), [1., 2., 3., 5.])
        self.assertEqual(crossover.Frame('right').point([1., 9.]), [9., 1.])
        self.assertEqual(crossover.Frame('bottom', -1).point([1., 9.]), [-1., -9.])

    def test_ring_positions_are_on_grid_and_cover_the_ring(self):
        ring = crossover.Ring.octagon(37.13, 4, self.grid)
        for t in (0, 5.137, 20.77, 40.3, ring.length):
            for value in ring.at(t):
                self.assertAlmostEqual(value / self.grid, round(value / self.grid), places=6)
        for t in (4.4, 23.7, 50.2):
            a, b = ring.arc(0, t), ring.arc(t, ring.length)
            self.assertEqual(a[-1], b[0])
            self.assertAlmostEqual(crossover._length(a) + crossover._length(b), ring.length, places=6)


class BiasedPad(Setup):
    def test_centred_shifted_and_short(self):
        pads = self.pads(4)
        pads._options = {False: [(6., 5., None)], True: [(5., 6., None)]}
        self.assertEqual(crossover.biased_pad(pads, [0, 10], False, 3, 3)['origin'], [0, 10])
        self.assertEqual(crossover.biased_pad(pads, [0, 10], False, 3, 0)['origin'], [0, 9.5])
        self.assertEqual(crossover.biased_pad(pads, [0, 10], True, 0, 3)['origin'], [.5, 10])
        self.assertAlmostEqual(crossover.biased_pad(pads, [0, 10], True, .2, .3)['short'], .5)


    def test_long_pad_lies_across_a_short_edge(self):
        pads = self.pads(4)
        pads._options = {False: [(12., 6., None)], True: [(6., 12., None)]}
        pads.width = 2.
        path = [[-20., 0.], [-6., 14.], [6., 14.], [20., 0.]]            # 12 um between two 45-degree edges, a thin wire
        wall = crossover.box_shape(pads.metals, [-30, 16.5, 30, 20], 1.5)       # nothing may reach out beyond the wire
        site, missing, blocker = crossover.find_landing(path, 14 * math.sqrt(2) + 5, 14 * math.sqrt(2) + 7, 0, pads, [wall], 1.5, crossover.Frame(),
                                                        self.grid, diagonal=False)
        self.assertIsNotNone(site, (missing, blocker))
        self.assertTrue(site.turned and site.vertical)
        self.assertEqual((site.direction, site.across), ('horizontal', 12.))
        self.assertAlmostEqual(site.box[3], 15., delta=.02)


class Windows(Setup):
    def plan(self, outer, inner, width, frame=None, **more):
        rings = {1: crossover.Ring.octagon(outer, width, self.grid), 2: crossover.Ring.octagon(inner, width, self.grid)}
        return crossover.plan_window(rings, [crossover.Cross('x', 1, 2, width, self.pads(width))], (), 1.5, frame, **more)

    def test_modes(self):
        self.assertEqual(self.plan(75, 64, 8).crosses['x'].mode, 'flat')
        folded = self.plan(26, 15, 8).crosses['x']
        self.assertEqual(folded.mode, 'folded')

    def test_bridges_are_mirror_images_and_end_on_their_landings(self):
        for outer, inner, width in ((75, 64, 8), (46, 16, 2), (30, 19, 8), (90, 17, 4)):
            for axis in ('top', 'left'):
                plan = self.plan(outer, inner, width, crossover.Frame(axis))
                self.assertTrue(plan.ok, (outer, inner, width, plan.where, plan.short))
                x = plan.crosses['x']
                flip = (lambda p: [-p[0], p[1]]) if axis == 'top' else (lambda p: [p[0], -p[1]])
                self.assertEqual([[v + 0. for v in flip(p)] for p in x.over], [[v + 0. for v in p] for p in x.under])
                self.assertEqual(x.under[0], x.outer.world_point)
                self.assertEqual(x.under[-1], x.inner.world_point)
                for a, b in zip(x.under, x.under[1:]):
                    dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
                    self.assertTrue(min(dx, dy) < 1e-9 or abs(dx - dy) < 1e-9)

    def test_obstacle_moves_a_landing_and_span_limits_it(self):
        free = self.plan(60, 40, 4).crosses['x']
        box = free.inner.box
        block = crossover.box_shape([self.layers['crossing']], box, 1.5)
        moved = self.plan(60, 40, 4, obstacles=[block]).crosses['x']
        self.assertGreater(geometry.polygon_distance(geometry._rect(moved.inner.box), geometry._rect(box)), 1.5 - 1e-6)
        rings = {1: crossover.Ring.octagon(60, 4, self.grid), 2: crossover.Ring.octagon(40, 4, self.grid, span=(0, 3))}
        failed = crossover.plan_window(rings, [crossover.Cross('x', 1, 2, 4, self.pads(4))], (), 1.5)
        self.assertFalse(failed.ok)
        self.assertGreater(failed.short, 0)
        self.assertEqual(failed.where, ('x', 'inner'))

    def test_halves_of_different_width(self):
        # +x halves and the underpass 10 um, -x halves and the body bridge 4 um: needs less room than 10 um everywhere.
        room = {}
        for thin in (10, 4):
            rings = {k: crossover.Ring.octagon(r, 10, self.grid, mirror_width=thin) for k, r in ((1, 44), (2, 30))}
            plan = crossover.plan_window(rings, [crossover.Cross('x', 1, 2, 10, (self.pads(10), self.pads(10)), thin)], (), 1.5)
            self.assertTrue(plan.ok, (thin, plan.where, plan.short))
            room[thin] = plan.crosses['x'].length
        self.assertLess(room[4], room[10])

    def test_underpass_wider_than_the_ring(self):
        # The pad is as wide as the underpass; beside the thinner ring it must still leave no notch at a turn.
        for outer, inner in ((60, 40), (46, 16), (30, 18)):
            rings = {k: crossover.Ring.octagon(r, 2, self.grid) for k, r in ((1, outer), (2, inner))}
            plan = crossover.plan_window(rings, [crossover.Cross('x', 1, 2, 3, self.pads(3), over_width=2)], (), 1.5)
            self.assertTrue(plan.ok, (outer, inner, plan.where, plan.short))
            for key, site, side in ((1, plan.crosses['x'].outer, 1), (2, plan.crosses['x'].inner, -1)):
                pad, wire = geometry._rect(site.box), rings[key].arc(site.t, rings[key].length, side)
                (x, y), box = site.point, site.box
                inwards = y - 1 - box[1] if site.direction == 'horizontal' else x - 1 - box[0] if side > 0 else box[2] - x - 1
                if site.diagonal or inwards < 1e-6:
                    continue                    # flush with the ring on the side it turns to
                for poly, box in crossover._pieces(crossover._clean(wire), 2)[1:]:
                    gap = geometry.polygon_distance(pad, poly)
                    self.assertTrue(gap <= 1e-9 or gap >= 1.5 - 1e-6, (outer, inner, key, gap))

    def test_square_rings(self):
        rings = {1: crossover.Ring.square(40, 4, self.grid), 2: crossover.Ring.square(12, 4, self.grid)}
        plan = crossover.plan_window(rings, [crossover.Cross('x', 1, 2, 4, self.pads(4))], (), 1.5)
        self.assertTrue(plan.ok, (plan.where, plan.short))

    def test_smallest_that_fits(self):
        self.assertAlmostEqual(crossover.smallest_that_fits(lambda v: v >= 47.3, 30, 100, .5), 47.5, delta=.51)
        self.assertIsNone(crossover.smallest_that_fits(lambda v: False, 30, 100, .5))
        for most in (3, 6, 8):                          # an error message costs a limited number of trials
            calls = []
            found = crossover.smallest_that_fits(lambda v: calls.append(v) or v >= 47.3, 30, 100, .5, most)
            self.assertLessEqual(len(calls), most)
            self.assertTrue(found is None or found >= 47.3 and found in calls)


class NestedCoils(unittest.TestCase):
    """2:1 (X over a foreign ring that hops) and 3:2 (two overlapping X) over a wide range of sizes."""

    def test_nested_windows_are_clean_and_connected(self):
        for name in NAMES:
            tech = profile(name)
            layers = select(tech)
            for turns in (2, 3):
                for diameter in (30, 60, 120):
                    for width in (2, 4, 8):
                        for gap in (3, 12, 30):
                            with self.subTest(tech=name, turns=turns, d=diameter, w=width, g=gap):
                                builder, plans = cases.nested(tech, layers, diameter, width, gap, turns)
                                self.assertEqual(builder.errors, [])
                                errors, parts = geometry.validate_geometry(builder.geometry, tech, ('P', 'S'))
                                self.assertEqual(errors, [])
                                self.assertEqual(parts, {'P': 1, 'S': 1})
                                self.assertEqual(len(plans), turns - 1)


if __name__ == '__main__':
    unittest.main()
