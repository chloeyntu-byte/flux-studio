"""Polyline legs: the written legs[].centerline is the redrawn path (interface path_um); a passive section without it
(older Flux / backfill) falls back to that path, not to a straight root -> free end line."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import flux_api
import interface_v1
import ds_compat
from test_interface_v1 import TECH, interface

B_HZ = ds_compat.fixture('b_hz', 'interface.input.json')


def top(x, y):
    return [x + 100.0, y + 50.0]


class LegCenterlineTests(unittest.TestCase):
    def polyline_iface(self):
        i = interface()
        i['active']['legs'].append(dict(magnet='IND_TAIL', leg='L2', min_width_um=3.96,
                                        path_um=[top(-9, 296), top(-9, 310), top(-29, 330), top(-29, 348)]))
        point = next(p for p in i['active']['connection_points'] if p['name'] == 'SN__VSS')
        point.update(at=top(-18, 321), bbox=[top(-20, 319), top(-16, 323)])     # on the 45-degree run
        i['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(i)
        return i

    def test_written_centerline_is_the_path(self):
        i = self.polyline_iface()
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(i), TECH)
        self.assertTrue(out['ok'], out['errors'])
        written = interface_v1.write_passive(i, out)
        tail = next(m for m in written['passive']['magnets'] if m['name'] == 'IND_TAIL')
        leg = next(l for l in tail['legs'] if l['leg'] == 'L2')
        frame = interface_v1._frame(i)
        expected = [frame.inverse_point(p) for p in i['active']['legs'][-1]['path_um']]
        self.assertEqual([[round(v, 6) for v in p] for p in leg['centerline']], [[round(v, 6) for v in p] for p in expected])
        straight = next(l for l in tail['legs'] if l['leg'] == 'L1')
        self.assertEqual(len(straight['centerline']), 2)                          # a straight leg stays two points

    def test_fallback_without_centerline(self):
        i = self.polyline_iface()
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(i), TECH)
        written = interface_v1.write_passive(i, out)
        legacy = copy.deepcopy(written)
        for magnet in legacy['passive']['magnets']:
            for leg in magnet['legs']:
                leg.pop('centerline', None)
        _metal, legs = interface_v1._passive_metal(legacy)
        frame = interface_v1._frame(i)
        expected = [frame.inverse_point(p) for p in i['active']['legs'][-1]['path_um']]
        self.assertEqual(len(legs[('IND_TAIL', 'L2')][0]), len(expected))         # the path, not root -> free end
        self.assertEqual(interface_v1.em_dependency_hash(legacy), interface_v1.em_dependency_hash(written))
        flagged = copy.deepcopy(legacy)
        for magnet in flagged['passive']['magnets']:
            for leg in magnet['legs']:
                leg['root'] = True
        interface_v1._passive_metal(flagged)                                        # no exception

    def test_archived_hz_tail(self):
        if not B_HZ.is_file():
            self.skipTest('b_hz interface not available')
        i = json.loads(B_HZ.read_text())
        out = flux_api.generate_assembly(interface_v1.assembly_from_interface(i), TECH)
        self.assertTrue(out['ok'], out['errors'])
        written = interface_v1.write_passive(i, out)
        tail = next(m for m in written['passive']['magnets'] if m['name'] == 'L_TAIL')
        frame = interface_v1._frame(i)
        for item in i['active']['legs']:
            if item.get('magnet') != 'L_TAIL':
                continue
            leg = next(l for l in tail['legs'] if l['leg'] == item['leg'])
            expected = [frame.inverse_point(p) for p in item['path_um']]
            with self.subTest(leg=item['leg']):
                self.assertEqual([[round(v, 6) for v in p] for p in leg['centerline']], [[round(v, 6) for v in p] for p in expected])


if __name__ == '__main__':
    unittest.main()
