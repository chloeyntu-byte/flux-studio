"""EM results are read with numpy: the launcher prefers a Python that has it, and a job says so before it solves."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import emx_adapter  # noqa: E402


class NumpyRequirementTests(unittest.TestCase):
    def select(self, first, second):
        """Selected interpreter when PATH gives `first` and an active environment gives `second` (True = has numpy)."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for name, has in (('path', first), ('env', second)):
                (tmp / name / 'bin').mkdir(parents=True)
                for exe in ('python', 'python3'):
                    f = tmp / name / 'bin' / exe
                    f.write_text('#!/bin/bash\nexit %d\n' % (0 if has else 1))
                    f.chmod(0o755)
            script = ('source "$1/scripts/select_python.sh"; tfgen_python_works() { return 0; }; HOME="$2/home" '
                      'CONDA_PREFIX="$2/env" VIRTUAL_ENV= PATH="$2/path/bin:$PATH" TFGEN_PYTHON= tfgen_select_python "$2"')
            out = subprocess.run(['bash', '-c', script, 'x', str(ROOT), str(tmp)], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, universal_newlines=True)
            return Path(out.stdout.strip()).relative_to(tmp).parts[0]

    def test_interpreter_with_numpy_is_preferred(self):
        self.assertEqual(self.select(False, True), 'env')

    def test_path_order_is_kept_when_both_have_it(self):
        self.assertEqual(self.select(True, True), 'path')

    def test_missing_numpy_stops_the_job_before_the_export(self):
        with mock.patch.dict(sys.modules, {'numpy': None}):
            with self.assertRaisesRegex(RuntimeError, 'no numpy.*TFGEN_PYTHON'):
                emx_adapter.export_layout({'status': 'prepared'}, None)


if __name__ == '__main__':
    unittest.main()
