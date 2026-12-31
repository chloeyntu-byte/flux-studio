"""One-time backfill of em.em_dep_hash for EM records written before scheme b (interface_v1 backfill-em-dep)."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import flux_api
import interface_v1
import magconn
import passive_top
from test_interface_v1 import TECH, fake_nport, interface
from test_keepouts_and_magconn import _gds

LPP = {'M1': (101, 0), 'M2': (104, 0), 'M3': (107, 0), 'M4': (110, 0), 'M5': (113, 0), 'M6': (116, 0), 'M7': (119, 0), 'M8': (118, 1),
       'M9': (125, 2), 'AP': (140, 0)}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='em-backfill-')
        d = self.dir = Path(self.tmp.name)
        os.chmod(d, 0o755)
        iface = interface()
        iface['top_assembly']['ring_hash'] = interface_v1.interface_ring_hash(iface)
        self.out = flux_api.generate_assembly(interface_v1.assembly_from_interface(iface), TECH)
        self.assertTrue(self.out['ok'], self.out['errors'])
        nport = fake_nport(self.out, touchstone='r.s7p', passive_cell='PTOP_CELL')
        written = interface_v1.write_passive(iface, self.out, nport)
        # an EM record of the former format: no em_dep_hash, no layer_bounds
        written['passive']['em'].pop('em_dep_hash', None)
        for m in written['passive']['magnets']:
            m.pop('layer_bounds', None)
        written['passive']['hash'] = passive_top.digest({k: v for k, v in written['passive'].items() if k not in ('revision', 'hash')})
        self.assertEqual(interface_v1.em_status(written), 'current')
        self.iface_path = d / 'interface.flux.json'
        self.iface_path.write_text(json.dumps(written))
        nport_path = self.nport_path = d / 'nport.json'
        nport_path.write_text(json.dumps(dict(nport, fingerprint=written['passive']['em']['fingerprint'])))
        # the frozen Passive GDS: geometry polygons and via enclosures on their drawing LPPs
        polys = [(LPP[p['layer']][0], LPP[p['layer']][1], p['points']) for p in self.out['geometry']['polygons']]
        for via in self.out['geometry']['vias']:
            for side in ('lower', 'upper'):
                (x0, y0), (x1, y1) = magconn.via_box(via, side)
                polys.append((LPP[via[side]][0], LPP[via[side]][1], [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]))
        self.gds = d / 'PTOP_CELL.gds'
        self.gds.write_bytes(_gds(dict(PTOP_CELL=dict(polys=polys))))
        layer_map = d / 'stack.layermap'
        layer_map.write_text(''.join('%s drawing %d %d\n%s pin 1%02d 0\n' % (n, l, t, n, l % 100) for n, (l, t) in LPP.items()))
        proc = d / 'stack.proc'
        proc.write_text(''.join('define %s = L%dT%d\nconductor 1 1 %s\n' % (n.lower(), l, t, n.lower()) for n, (l, t) in LPP.items()))
        (d / 'passive_stream').mkdir()
        self.job = d / 'passive_stream' / 'job.json'
        self.job.write_text(json.dumps(dict(source=dict(cell='PTOP_CELL'), gds_audit=dict(sha256=sha(self.gds)),
                                            inputs=dict(layer_map=dict(path=str(layer_map), sha256=sha(layer_map)),
                                                        process_file=dict(path=str(proc), sha256=sha(proc))))))

    def tearDown(self):
        self.tmp.cleanup()

    def run_fill(self, write=False, iface=None, gds=None):
        return interface_v1.backfill_em_dep(iface or self.iface_path, self.nport_path, gds or self.gds, write=write)

    def test_dry_run_and_write(self):
        report = self.run_fill()
        self.assertTrue(report['ok'], report['problems'])
        self.assertFalse(report['written'])
        self.assertEqual(report['layer_bounds'], passive_top.layer_bounds(self.out))      # GDS = geometry
        self.assertEqual(report['em_status'], 'current')
        self.assertEqual(report['em_status_after_decap_change'], 'current')
        self.assertNotIn('em_dep_hash', json.loads(self.iface_path.read_text())['passive']['em'])
        report = self.run_fill(write=True)
        self.assertTrue(report['written'])
        self.assertTrue(Path(report['backup']).is_file())
        data = json.loads(self.iface_path.read_text())
        em = data['passive']['em']
        self.assertEqual(em['em_dep_hash'], report['em_dep_hash'])
        self.assertEqual(em['em_dep_version'], interface_v1.EM_DEP_VERSION)
        self.assertEqual(em['backfill']['passive_gds']['sha256'], sha(self.gds))
        # every leg gets its drawn centre line (redrawn path, else root -> free end); no empty centerline
        self.assertTrue(all(leg.get('centerline') for m in data['passive']['magnets'] for leg in m['legs']))
        self.assertTrue(em['backfill']['checks'])
        # the Flux version is recorded: the commit of this checkout, or of the VERSION file of a package; a copy with
        # neither (git archive without VERSION) records 'unknown'
        import flux_version
        if flux_version.identity(ROOT).get('commit') or (ROOT / '.git_head').is_file():
            self.assertRegex(em['backfill']['flux'], r'^[0-9a-f]{7,40}$')
        else:
            self.assertEqual(em['backfill']['flux'], 'unknown')
        self.assertEqual(interface_v1.em_status(data), 'current')
        decap = copy.deepcopy(data)
        decap['active']['decap'] = dict(cells=['D0'])
        self.assertEqual(interface_v1.em_status(decap), 'current')
        moved = copy.deepcopy(data)
        moved['active']['connection_points'][0]['at'][1] -= 4.0
        self.assertEqual(interface_v1.em_status(moved), 'stale')
        again = self.run_fill()
        self.assertFalse(again['ok'])
        self.assertIn('already has em_dep_hash', again['problems'][0])
        # a record backfilled under an older EM_DEP_VERSION: --redo backfills it again and keeps the former receipt
        older = json.loads(self.iface_path.read_text())
        older['passive']['em']['em_dep_version'] = interface_v1.EM_DEP_VERSION - 1
        older['passive']['hash'] = passive_top.digest({k: v for k, v in older['passive'].items() if k not in ('revision', 'hash')})
        self.iface_path.write_text(json.dumps(older))
        redo = interface_v1.backfill_em_dep(self.iface_path, self.nport_path, self.gds, write=True, redo=True)
        self.assertTrue(redo['ok'], redo['problems'])
        em = json.loads(self.iface_path.read_text())['passive']['em']
        self.assertEqual(em['em_dep_version'], interface_v1.EM_DEP_VERSION)
        self.assertEqual(em['backfill']['redo_of']['em_dep_version'], interface_v1.EM_DEP_VERSION - 1)
        self.assertIn('re-backfill', em['backfill']['note'])

    def test_refusals(self):
        data = json.loads(self.iface_path.read_text())
        cases = {}
        changed = copy.deepcopy(data)
        changed['active']['keepouts'] = [{'layer': 'M9', 'bbox': [[0.0, 0.0], [1.0, 1.0]], 'name': 'new'}]
        cases['active changed'] = (changed, 'active / top_assembly differ')
        no_sections = copy.deepcopy(data)
        no_sections['passive']['em'].pop('interface_sections')
        cases['no sections'] = (no_sections, 'no interface_sections')
        other = copy.deepcopy(data)
        other['passive']['em']['assembly_hash'] = '0' * 64
        cases['other assembly'] = (other, 'assembly_hash')
        for name, (content, needle) in cases.items():
            with self.subTest(case=name):
                path = self.dir / ('case %s.json' % name)
                path.write_text(json.dumps(content))
                report = self.run_fill(iface=path)
                self.assertFalse(report['ok'])
                self.assertTrue(any(needle in p for p in report['problems']), report['problems'])
        other_gds = self.dir / 'other.gds'
        other_gds.write_bytes(self.gds.read_bytes() + b'\0\0')
        (self.dir / 'passive_stream').rename(self.dir / 'ps_saved')
        report = interface_v1.backfill_em_dep(self.iface_path, self.nport_path, other_gds, passive_job=self.dir / 'ps_saved' / 'job.json')
        self.assertFalse(report['ok'])
        self.assertTrue(any('not the frozen' in p for p in report['problems']))

    def test_cli(self):
        done = subprocess.run([sys.executable, '-B', str(ROOT / 'interface_v1.py'), 'backfill-em-dep', str(self.iface_path),
                               '--nport', str(self.nport_path), '--passive-gds', str(self.gds)], capture_output=True, text=True,
                              cwd=str(self.dir))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(json.loads(done.stdout)['ok'])


if __name__ == '__main__':
    unittest.main()
