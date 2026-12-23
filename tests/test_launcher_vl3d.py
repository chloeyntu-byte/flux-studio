"""A missing optional 3D-preview path (a flux_config.sh copied from another machine) turns the preview off
instead of stopping the launch."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MissingVl3dPathTests(unittest.TestCase):
    def test_missing_vl3d_paths_turn_the_preview_off(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        shutil.copytree(ROOT / 'scripts', tmp / 'scripts')
        (tmp / 'flux_config.sh').write_text(
            'export FLUX_VL3D_ROOT="${FLUX_VL3D_ROOT:-%s}"\n'
            'export FLUX_VL3D_PYTHONPATH="${FLUX_VL3D_PYTHONPATH:-%s}"\n' % (tmp / 'no-viewer', tmp / 'no-site'))
        env = {k: v for k, v in os.environ.items() if not k.startswith('FLUX_VL3D')}
        out = subprocess.run(['bash', '-c', 'source scripts/select_python.sh; tfgen_load_config .; '
                              'echo "rc=$? root=[$FLUX_VL3D_ROOT] pp=[$FLUX_VL3D_PYTHONPATH]"'],
                             cwd=tmp, env=env, capture_output=True, text=True)
        self.assertIn('rc=0 root=[] pp=[]', out.stdout)
        self.assertIn('the 3D preview is turned off', out.stderr)


if __name__ == '__main__':
    unittest.main()
