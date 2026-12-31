"""A campaign keeps the exact applied source while the layout editor changes."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import app
import backend
import cadence


class FrozenSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='flux frozen source ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        (self.workspace / 'cds.lib').write_text('DEFINE Design ../design\n')
        self.library = self.root / 'design'
        self.library.mkdir()
        self.runtime = dict(user='designer', workspace=str(self.workspace),
                            cds_lib=str(self.workspace / 'cds.lib'), virtuoso='/native/virtuoso',
                            environment={'LD_LIBRARY_PATH': '/native/only', 'PYTHONPATH': None},
                            env_file=None, helper_dirs=[])
        tech = dict(library='Design', library_path=str(self.library), technology='ActualTech',
                    technology_path=str(self.root / 'tech'), layers=[{'name': 'M1', 'order': 1},
                    {'name': 'M2', 'order': 2}, {'name': 'M3', 'order': 3}], vias=[])
        self.entry = dict(name='Design', workspace=str(self.workspace), cds_lib=self.runtime['cds_lib'],
                          technology='ActualTech', available=True, _tech=tech,
                          layers=tech['layers'], model_default_layers={})
        self.design = dict(model='octagonal_inductor', library='Design', cell='Candidate',
                           parameters={'turns': 2, 'width': 8}, layers={})
        for name, value in [('LIBRARIES', {'Design': self.entry}), ('RUNTIME', self.runtime)]:
            p = patch.object(backend, name, value)
            p.start()
            self.addCleanup(p.stop)

    def capture(self):
        return backend.capture_generation_context(self.design, expected_library=self.entry)

    def test_explicit_native_runtime_ignores_changed_global_environment(self):
        proc = Mock(returncode=0)
        proc.communicate.return_value = ('TFGEN_SUCCESS\n', None)
        job = self.root / 'job'
        job.mkdir()
        with patch.object(cadence, 'RUNTIME_ENV', {'LD_LIBRARY_PATH': '/wrong/gui'}), \
             patch.object(cadence, 'VIRTUOSO', '/wrong/virtuoso'), \
             patch.object(cadence, 'ENV_FILE', '/wrong/setup'), \
             patch.object(cadence.os, 'geteuid', return_value=1000), \
             patch.object(cadence.subprocess, 'Popen', return_value=proc) as spawn, \
             patch.object(cadence.runtime_config, 'native_environment', return_value={'PATH': '/native'}) as env:
            cadence.run_skill('printf("TFGEN_SUCCESS\\n")', self.workspace, job,
                              cds_lib=self.runtime['cds_lib'], runtime=self.runtime)
        self.assertEqual(env.call_args[0][1], self.runtime['environment'])
        self.assertIn('/native/virtuoso', spawn.call_args[0][0])
        self.assertNotIn('/wrong/virtuoso', spawn.call_args[0][0])
        self.assertNotIn('/wrong/setup', spawn.call_args[0][0])
        with self.assertRaisesRegex(ValueError, 'different workspace'):
            cadence.run_skill('', '/elsewhere', job, runtime=self.runtime)


if __name__ == '__main__':
    unittest.main()
