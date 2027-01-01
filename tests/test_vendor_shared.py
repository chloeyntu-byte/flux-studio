"""The shared package v0.3.12 vendored into Flux: the copy is intact and Flux's wrappers reproduce the golden vectors.

The golden inputs are not part of Flux: they are used when VCO_SHARED_GOLDEN, or ``vco_shared_golden`` in edition_data.json,
names the ``golden`` folder of a checkout of the same version.  The Flux entry points (not vcoif itself) are run on them:
``passive_top.digest`` / ``canonical_json``, ``interface_v1.interface_ring_hash``, ``magconn.normalize_shared``,
``interface_v1.read_connection_points`` (pin-mode rule), ``emx_adapter.read_touchstone`` / ``write_touchstone``.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
VENDOR = ROOT / '_vendor' / 'vco_shared'
EXPECT = '0.3.12'

import edition_data
import emx_adapter
import interface_v1
import magconn
import passive_top


def _golden():
    """The golden folder of the shared package, version EXPECT, or None."""
    given = os.environ.get('VCO_SHARED_GOLDEN') or edition_data.get('vco_shared_golden')
    try:
        same = given and (Path(given).parent / 'VERSION').read_text().strip() == EXPECT
    except OSError:
        same = False
    return Path(given) if same and Path(given).is_dir() else None


GOLDEN = _golden()


def _load(path):
    with open(str(path)) as handle:
        return json.load(handle)


class VendorCopy(unittest.TestCase):
    def test_the_copy_is_intact(self):
        spec = importlib.util.spec_from_file_location('flux_check_vendor', str(VENDOR / 'check_vendor.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.check_sums(str(VENDOR)), [])
        self.assertEqual(module.check_version(str(VENDOR), EXPECT), (EXPECT, []))

    @unittest.skipUnless(GOLDEN, 'golden vectors not available')
    def test_check_vendor_passes(self):
        done = subprocess.run([sys.executable, '-B', str(VENDOR / 'check_vendor.py'), str(VENDOR), '--golden', str(GOLDEN),
                               '--expect-version', EXPECT],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_version_marker(self):
        self.assertEqual((VENDOR / 'VERSION').read_text().strip(), EXPECT)

    def test_flux_keeps_no_hash_rule_of_its_own(self):
        import inspect
        from _vendor.vco_shared import vcoif
        for fn, needle in ((passive_top.digest, 'vcoif.section_hash'), (passive_top.canonical_json, 'vcoif.canonical'),
                           (passive_top._grid, 'vcoif.snap_tree'), (interface_v1.interface_ring_hash, 'vcoif.ring_hash'),
                           (magconn.normalize_shared, 'vcoif.normalize_shared')):
            self.assertIn(needle, inspect.getsource(fn), fn.__name__)
        self.assertEqual(passive_top.HASH_GRID, vcoif.GRID)


def _call(fn, *args):
    try:
        return {'value': fn(*args)}
    except Exception as exc:      # noqa: BLE001  the edge vectors expect OverflowError / ValueError for NaN and inf
        return {'error': type(exc).__name__}


def _same(got, want, message=False):
    if 'error' in want:
        return got.get('error') == want['error']
    return got == want


@unittest.skipUnless(GOLDEN, 'golden vectors not available')
class InterfaceGolden(unittest.TestCase):
    def test_flux_wrappers_reproduce_every_interface_vector(self):
        files = sorted((GOLDEN / 'interface').glob('*.json'))
        self.assertGreaterEqual(len(files), 270)
        failures = []
        for path in files:
            case = _load(path)
            x, exp = case['input'], case['expected']
            if not _same(_call(passive_top.digest, x), exp['hash']):
                failures.append('%s hash' % case['id'])
            if 'sections' in exp:
                got = {k: _call(passive_top.digest, v) for k, v in sorted(x.items()) if isinstance(v, dict)}
                if not all(_same(got[k], v) for k, v in exp['sections'].items()) or set(got) != set(exp['sections']):
                    failures.append('%s sections' % case['id'])
            if 'ring_hash' in exp and not _same(_call(interface_v1.interface_ring_hash, x), exp['ring_hash']):
                failures.append('%s ring_hash' % case['id'])
            if 'normalize_shared' in exp:
                want = exp['normalize_shared']
                try:
                    got = {'value': magconn.normalize_shared(x['passive']['options']['shared_ground_conductors'])}
                except ValueError as exc:
                    got = {'error': 'ValueError', 'message': str(exc)}
                if got != want:
                    failures.append('%s normalize_shared' % case['id'])
            if 'pin_mode' in exp:
                want = exp['pin_mode']
                try:
                    interface_v1.read_connection_points(x)
                    got = {'value': None}
                except ValueError as exc:
                    got = {'error': 'ValueError', 'message': str(exc)}
                if 'error' in want:
                    if got != want:
                        failures.append('%s pin_mode %s' % (case['id'], got))
                elif 'error' in got:
                    failures.append('%s pin_mode %s' % (case['id'], got))
        self.assertEqual(failures, [])


@unittest.skipUnless(GOLDEN and importlib.util.find_spec('numpy'), 'golden vectors and numpy needed')
class TouchstoneGolden(unittest.TestCase):
    def test_read_strict_matches_flux_reference_values(self):
        doc = _load(GOLDEN / 'touchstone' / 'expected.json')
        failures = []
        for name, exp in sorted(doc['read'].items()):
            want = exp['strict_flux']
            ports = int(name.rsplit('.s', 1)[1][:-1])
            try:
                net = emx_adapter.read_touchstone(str(GOLDEN / 'touchstone' / name), ports)
                got = dict(freq_hz=[r['frequency_hz'] for r in net['rows']], z0=net['reference_ohms'],
                           s=[[[[float(v.real), float(v.imag)] for v in row] for row in r['s']] for r in net['rows']])
            except ValueError as exc:
                got = {'error': str(exc)}
            if 'error' in want:
                if 'error' not in got:
                    failures.append('%s accepted' % name)
            elif got != {k: want[k] for k in ('freq_hz', 'z0', 's')}:
                failures.append('%s %s' % (name, got.get('error', 'values differ')))
        self.assertEqual(failures, [])

    def test_write_is_byte_identical_to_flux(self):
        doc = _load(GOLDEN / 'touchstone' / 'expected.json')
        tmp = tempfile.mkdtemp(prefix='flux-vendor-snp-')
        try:
            for name, net in sorted(doc['flux_written'].items()):
                count = len(net['s'][0])
                network = dict(port_count=count, reference_ohms=net['z0'],
                               rows=[dict(frequency_hz=f, s=[[complex(*v) for v in row] for row in m])
                                     for f, m in zip(net['freq_hz'], net['s'])])
                emx_adapter.write_touchstone(os.path.join(tmp, name), network, net['comment'])
                self.assertEqual((Path(tmp) / name).read_bytes(), (GOLDEN / 'touchstone' / name).read_bytes(), name)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
