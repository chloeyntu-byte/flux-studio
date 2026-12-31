"""Contract §19: Active M9 contact strips (keep-outs of kind contact_strip) reaching between the legs."""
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
from test_interface_v1 import TECH, fake_nport, interface

# Passive_TOP at (100, 50): tank leg L1 spans x 80..90, L2 x 110..120 (TOP frame) below the coil.
CP_BOX = [[88.0, -54.0], [90.0, -52.0]]          # strip / L1 overlap = the TANK_P__B0 pin


def strip(**extra):
    item = {'name': 'CT_MAIN M9 strip B0', 'layer': 'M9', 'bbox': [[88.0, -54.0], [100.0, -52.0]], 'kind': 'contact_strip',
            'net': 'TANK_P', 'connection_point': 'TANK_P__B0', 'points': ['TANK_P__B0']}
    item.update(extra)
    return {k: v for k, v in item.items() if v is not None}


def iface_with(item):
    i = interface()
    cp = next(p for p in i['active']['connection_points'] if p['name'] == 'TANK_P__B0')
    cp.update(at=[89.0, -53.0], bbox=copy.deepcopy(CP_BOX))
    i['active']['keepouts'] = [item]
    i['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(i)
    return i


def build(item):
    i = iface_with(item)
    return i, flux_api.generate_assembly(interface_v1.assembly_from_interface(i), TECH)


def codes(out):
    return [(e['code'], e['message']) for e in out['errors']]


class ContactStripTests(unittest.TestCase):
    def test_between_the_legs_is_accepted_and_current(self):
        i, out = build(strip())
        self.assertTrue(out['ok'], codes(out))
        written = interface_v1.write_passive(i, out, fake_nport(out))
        self.assertEqual(interface_v1.em_status(written), 'current')
        longer = copy.deepcopy(written)
        longer['active']['keepouts'][0]['bbox'][1][0] = 104.0                 # the strip changes: no EM input
        self.assertEqual(interface_v1.em_status(longer), 'current')
        self.assertEqual(interface_v1.em_dependency(written)['active']['keepouts'], [])
        moved = copy.deepcopy(written)
        cp = next(p for p in moved['active']['connection_points'] if p['name'] == 'TANK_P__B0')
        cp['at'][1] -= 2.0
        cp['bbox'] = [[88.0, -56.0], [90.0, -54.0]]
        self.assertEqual(interface_v1.em_status(moved), 'stale')

    def test_too_close_to_the_other_leg(self):
        _i, out = build(strip(bbox=[[88.0, -54.0], [109.0, -52.0]]))          # 1 um from L2 (M9 needs 2)
        self.assertFalse(out['ok'])
        self.assertIn('assembly_keepout_spacing', [c for c, _m in codes(out)])

    def test_overlap_outside_the_connection_point_box(self):
        _i, out = build(strip(bbox=[[84.0, -54.0], [100.0, -52.0]]))          # overlaps L1 from x 84, the pin is 88..90
        self.assertFalse(out['ok'])
        self.assertTrue(any(c == 'assembly_contact_strip' and 'outside its connection-point' in m for c, m in codes(out)), codes(out))

    def test_ownership(self):
        cases = {
            'fields agree': (strip(), True),
            'no fields: inferred': (strip(net=None, connection_point=None, points=None), True),
            'only points': (strip(net=None, connection_point=None), True),
            'connection_point on the other leg': (strip(connection_point='TANK_N__B0', points=['TANK_N__B0'], net='TANK_N'), False),
            'points differ': (strip(points=['TANK_P__GM']), False),
            'net differs': (strip(net='TANK_N'), False),
            'unknown connection point': (strip(connection_point='NOPE', points=['NOPE']), False),
        }
        for name, (item, ok) in cases.items():
            with self.subTest(case=name):
                _i, out = build(item)
                self.assertEqual(out['ok'], ok, codes(out))
                if not ok:
                    self.assertIn('assembly_contact_strip', [c for c, _m in codes(out)])
        _i, out = build(strip(net=None, connection_point=None, points=None, bbox=[[93.0, -54.0], [100.0, -52.0]]))
        self.assertFalse(out['ok'])                                             # meets no connection-point box
        self.assertTrue(any('meets the connection-point boxes of no leg' in m for _c, m in codes(out)), codes(out))

    def test_root_flag_does_not_crash(self):
        i, out = build(strip())
        written = interface_v1.write_passive(i, out, fake_nport(out))
        flagged = copy.deepcopy(written)
        for magnet in flagged['passive']['magnets']:
            for leg in magnet['legs']:
                leg['root'] = True                                               # temporary passive sections
        self.assertIn(interface_v1.em_status(flagged), ('current', 'stale'))
        interface_v1.em_dependency_hash(flagged)


if __name__ == '__main__':
    unittest.main()


class ContactStripHashTests(unittest.TestCase):
    """The excluded strips take no part in the EM dependency: with or without them (or reordered) the hash is equal."""
    def test_with_and_without(self):
        i, out = build(strip())
        self.assertTrue(out['ok'], codes(out))
        written = interface_v1.write_passive(i, out)
        # (hash only, no assembly): a regular keep-out near the tank and a second strip
        written['active']['keepouts'] += [{'layer': 'M9', 'bbox': [[100.0, 40.0], [102.0, 42.0]], 'name': 'regular near the tank'}]
        base = interface_v1.em_dependency_hash(written)
        without = copy.deepcopy(written)
        without['active']['keepouts'] = [k for k in without['active']['keepouts'] if k.get('kind') != 'contact_strip']
        self.assertEqual(interface_v1.em_dependency_hash(without), base)
        reordered = copy.deepcopy(written)
        reordered['active']['keepouts'] = reordered['active']['keepouts'][::-1]
        self.assertEqual(interface_v1.em_dependency_hash(reordered), base)
        renamed = copy.deepcopy(written)
        for k in renamed['active']['keepouts']:
            if k.get('kind') == 'contact_strip':
                k.update(net='X', connection_point='Y', points=['Y'])
        self.assertEqual(interface_v1.em_dependency_hash(renamed), base)
        regular = copy.deepcopy(written)
        regular['active']['keepouts'][1]['bbox'][1][0] += 1.0                   # the regular one still counts
        self.assertNotEqual(interface_v1.em_dependency_hash(regular), base)


class ContactStructureTests(unittest.TestCase):
    """EM_DEP_VERSION 5: kind contact with points / connection_point is an Active contact structure too."""
    def test_contact_with_points_is_a_strip(self):
        contact = strip(kind='contact', net=None, connection_point=None)            # hz_r12 style: kind contact + points
        _i, out = build(contact)
        self.assertTrue(out['ok'], codes(out))
        _i, out = build(dict(contact, bbox=[[84.0, -54.0], [100.0, -52.0]]))       # overlap outside the box
        self.assertTrue(any(c == 'assembly_contact_strip' for c, _m in codes(out)), codes(out))
        plain = {'layer': 'M9', 'bbox': [[84.0, -54.0], [100.0, -52.0]], 'kind': 'contact', 'name': 'no points'}
        _i, out = build(plain)                          # an ordinary keep-out: overlaps L1 outside the declared landing
        self.assertIn('assembly_keepout', [c for c, _m in codes(out)])

    def test_marked_and_unmarked_hash_alike(self):
        """hz_r12 marks the strips kind contact + points, r13-pre kind contact_strip + net + connection_point."""
        i, out = build(strip())
        written = interface_v1.write_passive(i, out)
        r12 = copy.deepcopy(written)
        r12['active']['keepouts'] = [strip(kind='contact', net=None, connection_point=None)]
        r13 = copy.deepcopy(written)
        r13['active']['keepouts'] = [strip()]
        self.assertEqual(interface_v1.em_dependency_hash(r12), interface_v1.em_dependency_hash(r13))
        plain = copy.deepcopy(written)
        plain['active']['keepouts'] = [{'layer': 'M9', 'bbox': [[88.0, -54.0], [100.0, -52.0]], 'kind': 'contact', 'name': 'x'}]
        # v6: distance only -- the unmarked keep-out of the same geometry is excluded as well
        self.assertEqual(interface_v1.em_dependency_hash(plain), interface_v1.em_dependency_hash(r13))

