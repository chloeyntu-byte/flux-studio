"""drawn_spacing: the space check on the merged outline, and the filler of a slot."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import drawn_spacing


def rect(x0, y0, x1, y1, net='P', layer='M9'):
    return dict(layer=layer, net=net, width=2.0, points=[[x0, y0], [x1, y0], [x1, y1], [x0, y1]])


def worst(*polygons, **extra):
    found = drawn_spacing.violations(list(polygons), lambda layer, width: 2.0, **extra)
    return {layer: round(items[0][0], 3) for layer, items in found.items()}


class SpaceTests(unittest.TestCase):
    def test_gap_between_two_shapes(self):
        self.assertEqual(worst(rect(0, 0, 10, 3), rect(0, 4.5, 10, 8, 'S')), {'M9': 1.5})
        self.assertEqual(worst(rect(0, 0, 10, 3), rect(0, 5, 10, 8, 'S')), {})
        self.assertEqual(worst(rect(0, 0, 10, 3), rect(0, 4.5, 10, 8, 'S', 'M8')), {})
        self.assertEqual(worst(rect(0, 0, 10, 3), rect(0, 4.995, 10, 8, 'S')), {'M9': 1.995})
        self.assertEqual(worst(rect(0, 0, 10, 3), rect(0, 4.998, 10, 8, 'S'), tolerance=0.002), {})

    def test_corner_to_corner(self):
        self.assertEqual(worst(rect(0, 0, 3, 3), rect(4, 4, 8, 8)), {'M9': 1.414})

    def test_a_gap_under_a_join_is_no_gap(self):
        low, high = rect(0, 0, 10, 3), rect(0, 4, 10, 7)
        self.assertEqual(worst(low, high), {'M9': 1.0})
        self.assertEqual(worst(low, high, rect(0, 2, 10, 5)), {})

    def test_slot_and_wedge_between_shapes_that_touch(self):
        # A 1 um slot closed at one end, and a 45-degree wire leaving a plate in an acute wedge.
        self.assertEqual(worst(rect(0, 0, 10, 3), rect(0, 4, 10, 7), rect(0, 0, 3, 7)), {'M9': 1.0})
        wire = dict(layer='M9', net='P', width=2.0, points=[[3, 2], [5, 2], [15, 12], [13, 12]])
        self.assertLess(worst(rect(0, 0, 10, 3), wire)['M9'], 0.01)

    def test_near_limits_the_search(self):
        shapes = [rect(0, 0, 10, 3), rect(0, 4.5, 10, 8, 'S')]
        self.assertEqual(worst(*shapes, near=[4, 2, 5, 4]), {'M9': 1.5})
        self.assertEqual(worst(*shapes, near=[40, 2, 50, 4]), {})

    def close(self, *polygons):
        """Fill slots until none is left; returns the number of fills."""
        shapes = list(polygons)
        for count in range(5):
            found = drawn_spacing.violations(shapes, lambda layer, width: 2.0)
            if not found:
                return count
            points = drawn_spacing.filler(found['M9'][0][4], found['M9'][0][5], 2.0, 0.01)
            self.assertIsNotNone(points)
            for x, y in points:
                self.assertAlmostEqual(x, round(x, 2), places=9)
                self.assertAlmostEqual(y, round(y, 2), places=9)
            shapes.append(dict(layer='M9', net='P', width=2.0, points=points))
        self.fail('slot still open')

    def test_filler(self):
        self.assertEqual(self.close(rect(0, 0, 10, 3), rect(0, 4, 10, 7), rect(0, 0, 3, 7)), 1)
        wire = dict(layer='M9', net='P', width=2.0, points=[[3, 2], [5, 2], [15, 12], [13, 12]])
        self.assertGreaterEqual(self.close(rect(0, 0, 10, 3), wire), 1)
        self.assertIsNone(drawn_spacing.filler(((0, 0), (5, 5)), ((1, 0), (6, 5)), 2.0, 0.01))


if __name__ == '__main__':
    unittest.main()
