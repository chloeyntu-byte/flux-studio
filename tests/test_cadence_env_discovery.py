"""nport_checks' Spectre uses the same Cadence environment discovery as the EMX / Virtuoso children
(runtime_config.cadence_env_file), with this machine's bridge script as its default."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import nport_checks
import runtime_config


class CadenceEnvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='cadence-env-')
        self.dir = Path(self.tmp.name)
        self.env_script = self.dir / 'bridge env.sh'
        self.env_script.write_text('true\n')
        self.config_script = self.dir / 'from_config.sh'
        self.config_script.write_text('true\n')

    def tearDown(self):
        self.tmp.cleanup()

    def test_order(self):
        clean = {k: v for k, v in os.environ.items() if k != 'TFGEN_CADENCE_ENV'}
        with patch.dict(os.environ, clean, clear=True), patch.object(runtime_config, 'CONFIG_ROOT', self.dir):
            self.assertIsNone(runtime_config.cadence_env_file())
            self.assertEqual(runtime_config.cadence_env_file(default=str(self.env_script)), str(self.env_script.resolve()))
            self.assertIsNone(runtime_config.cadence_env_file(default=str(self.dir / 'absent.sh')))
            (self.dir / 'flux_config.sh').write_text('# local\nexport TFGEN_CADENCE_ENV=from_config.sh\n')
            self.assertEqual(runtime_config.cadence_env_file(default=str(self.env_script)), str(self.config_script.resolve()))
            with patch.dict(os.environ, {'TFGEN_CADENCE_ENV': str(self.env_script)}):
                self.assertEqual(runtime_config.cadence_env_file(), str(self.env_script.resolve()))
            with patch.dict(os.environ, {'TFGEN_CADENCE_ENV': str(self.dir / 'missing.sh')}):
                with self.assertRaisesRegex(ValueError, 'TFGEN_CADENCE_ENV'):
                    runtime_config.cadence_env_file()

    def test_nport_checks_default(self):
        clean = {k: v for k, v in os.environ.items() if k != 'TFGEN_CADENCE_ENV'}
        fake = self.dir / 'spectre'
        fake.write_text('#!/bin/sh\nexit 1\n')
        fake.chmod(0o755)
        clean['TFGEN_SPECTRE'] = str(fake)
        with patch.dict(os.environ, clean, clear=True), patch.object(runtime_config, 'CONFIG_ROOT', self.dir), \
                patch.object(runtime_config, 'DEFAULT_CADENCE_ENV', str(self.env_script)):
            self.assertEqual(nport_checks.spectre_command(), (str(self.env_script.resolve()), str(fake)))
        with patch.dict(os.environ, clean, clear=True), patch.object(runtime_config, 'CONFIG_ROOT', self.dir), \
                patch.object(runtime_config, 'DEFAULT_CADENCE_ENV', str(self.dir / 'absent.sh')):
            self.assertEqual(nport_checks.spectre_command(), (None, str(fake)))
            work = self.dir / 'work'
            sim, why = nport_checks.spectre_q(self.dir / 'x.s2p', ['A', 'B'], ('A', 'B'), [], [1.0], work)
            self.assertIsNone(sim)
            self.assertIn('no Cadence environment script was found', why)


if __name__ == '__main__':
    unittest.main()
