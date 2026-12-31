"""EM_DEP_VERSION 6: Active contact structures by distance (CONTACT_STRIP_MIN_PASSIVE_GAP_UM, contact_strip_clearance)."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import flux_api
import interface_v1
import passive_top
from test_contact_strip import build, codes, iface_with, strip
from test_interface_v1 import TECH, fake_nport
import ds_compat

# Passive_TOP at (100, 50): tank leg L1 spans x 80..90, L2 x 110..120 (TOP); the B0 pin box is x 88..90, y -54..-52.


class ClearanceTests(unittest.TestCase):
    def setUp(self):
        i, out = build(strip())
        self.assertTrue(out['ok'], codes(out))
        self.out = out
        self.written = interface_v1.write_passive(i, out, fake_nport(out))

    def classify(self, bbox, **extra):
        item = strip(bbox=bbox, **extra)
        return interface_v1.contact_strip_clearance(self.written, item), item

    def test_vertical_strip_between_the_legs_is_excluded(self):
        c, _item = self.classify([[88.0, -54.0], [100.0, -52.0]])
        self.assertTrue(c['candidate'])
        self.assertEqual(c['connection_points'], ['TANK_P__B0'])
        self.assertTrue(c['excluded'], c)
        self.assertEqual(interface_v1.em_status(self.written), 'current')

    def test_exactly_5_um_counted_5005_excluded(self):
        at5, item = self.classify([[88.0, -54.0], [105.0, -52.0]])              # exactly 5.000 um from L2: counted
        self.assertAlmostEqual(at5['clearance_um'], 5.0, places=6)
        self.assertFalse(at5['excluded'])
        changed = copy.deepcopy(self.written)
        changed['active']['keepouts'] = [item]
        self.assertEqual(interface_v1.em_status(changed), 'stale')              # an EM input
        _i, out = build(item)
        self.assertIn('assembly_contact_strip_gap', [c for c, _m in codes(out)])
        clear, item = self.classify([[88.0, -54.0], [104.995, -52.0]])          # 5.005 um: excluded
        self.assertAlmostEqual(clear['clearance_um'], 5.005, places=6)
        self.assertTrue(clear['excluded'])
        _i, out = build(item)
        self.assertTrue(out['ok'], codes(out))

    def test_window_is_twice_the_gap(self):
        self.assertEqual(interface_v1.CONTACT_STRIP_WINDOW_FACTOR, 2)
        # strip beside the pin only: the own leg outside the window is 10 um away
        c, _ = self.classify([[88.0, -54.0], [100.0, -52.0]])
        self.assertAlmostEqual(c['clearance_um'], 10.0, places=6)

    def test_parallel_bus_counted(self):
        # a bus beside leg L1, 3 um off it, running along the leg (no connection point): an EM input
        bus = {'layer': 'M9', 'bbox': [[93.0, -120.0], [95.0, -60.0]], 'name': 'CT_AUX-like bus', 'kind': 'm9'}
        c = interface_v1.contact_strip_clearance(self.written, bus)
        self.assertFalse(c['candidate'])
        self.assertAlmostEqual(c['clearance_um'], 3.0, places=6)
        self.assertIn('CT_AUX-like bus', [k['name'] for k in interface_v1.em_dependency(dict(
            self.written, active=dict(self.written['active'], keepouts=[bus])))['active']['keepouts']])
        # the same distance on a strip that does touch its pin: counted as well
        strip_bus, _ = self.classify([[88.0, -54.0], [107.0, -52.0]])            # 3 um from L2
        self.assertFalse(strip_bus['excluded'])

    def test_marking_conflicts(self):
        _i, out = build(strip(bbox=[[88.0, -54.0], [107.0, -52.0]]))             # marked, 3 um: error
        self.assertIn('assembly_contact_strip_gap', [c for c, _m in codes(out)])
        unmarked = {'layer': 'M9', 'bbox': [[88.0, -54.0], [100.0, -52.0]], 'name': 'unmarked', 'kind': 'm9'}
        _i, out = build(unmarked)                                                  # clear by distance, not marked: error
        self.assertIn('assembly_contact_strip_gap', [c for c, _m in codes(out)])

    def test_marking_plays_no_part_in_the_hash(self):
        a = copy.deepcopy(self.written)
        a['active']['keepouts'] = [strip(bbox=[[88.0, -54.0], [105.0, -52.0]])]          # counted: hashed
        b = copy.deepcopy(a)
        b['active']['keepouts'][0].update(kind='m9', net='X')
        b['active']['keepouts'][0].pop('connection_point')
        b['active']['keepouts'][0].pop('points')
        self.assertEqual(interface_v1.em_dependency_hash(a), interface_v1.em_dependency_hash(b))

    def test_polyline_leg_window(self):
        line = [[0.0, 0.0], [0.0, -20.0], [20.0, -20.0]]
        box = passive_top._rect_points([[-2.0, -19.0], [2.0, -17.0]])
        windows = passive_top.leg_window(line, 4.0, box, 5.0)
        import magconn

        def inside(p):
            return any(magconn.point_in(p, w) for w in windows)
        self.assertTrue(inside([0.0, -12.5]))          # 5 um up the leg from the box (extend 5 given)
        self.assertFalse(inside([0.0, -11.0]))
        self.assertTrue(inside([1.5, -21.5]))          # around the corner
        self.assertTrue(inside([4.0, -20.0]))          # 2 um past the corner: s = 18 + 1 + 5 = 24 -> x 4
        self.assertFalse(inside([4.5, -20.0]))

    def test_root_flag_window(self):
        flagged = copy.deepcopy(self.written)
        for magnet in flagged['passive']['magnets']:
            for leg in magnet['legs']:
                leg['root'] = True
                leg.pop('centerline', None)
        interface_v1.contact_strip_clearance(flagged, strip())          # falls back to the box as window, no exception


class CrossRepoTests(unittest.TestCase):
    def test_public_function_for_layout_gen(self):
        code = ('import sys; sys.path[:0] = [%r]; import interface_v1; '
                'assert interface_v1.CONTACT_STRIP_MIN_PASSIVE_GAP_UM == 5.0; '
                'assert callable(interface_v1.contact_strip_clearance); '
                'bad = [m for m in sys.modules if m.split(".")[0] in ("tkinter", "_tkinter")]; assert not bad, bad' % str(ROOT))
        done = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, cwd='/tmp')
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == '__main__':
    unittest.main()
