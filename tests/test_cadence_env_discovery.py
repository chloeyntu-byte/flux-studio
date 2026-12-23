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

    def test_discover_runtime_falls_back_to_default_cadence_env(self):
        from types import SimpleNamespace
        import cadence
        ws = self.dir / 'ws'
        (ws / 'bin').mkdir(parents=True)
        (ws / 'cds.lib').write_text('DEFINE d d\n')
        binary = ws / 'bin/virtuoso'
        binary.write_text('#!/bin/sh\n')
        binary.chmod(0o755)
        me = os.stat(str(ws)).st_uid
        users = {me: SimpleNamespace(pw_uid=me, pw_name='me')}
        project = SimpleNamespace(stat=lambda: SimpleNamespace(st_uid=me), parent=ws)
        def discover(default):
            with patch.dict(os.environ, {'PATH': str(binary.parent)}, clear=True), \
                    patch.object(runtime_config, 'CONFIG_ROOT', self.dir), patch.object(runtime_config, 'ROOT', project), \
                    patch.object(runtime_config, 'DEFAULT_CADENCE_ENV', default), \
                    patch.object(runtime_config, 'discover_source_process', return_value=None), \
                    patch.object(runtime_config.pwd, 'getpwuid', side_effect=lambda u: users[u]), \
                    patch.object(runtime_config.pwd, 'getpwnam', side_effect=lambda n: users[me]), \
                    patch.object(runtime_config.os, 'geteuid', return_value=me), patch.object(runtime_config.os, 'getuid', return_value=me):
                return runtime_config.discover_runtime(workspace=str(ws))
        self.assertEqual(discover(str(self.env_script))['env_file'], str(self.env_script))
        self.assertIsNone(discover(None)['env_file'])

    def test_license_failure_gets_an_actionable_hint(self):
        import cadence
        out = '*Error* Failed to check out Design Framework II license'
        detail = cadence.failure_detail(out, 1, [out])
        self.assertIn('TFGEN_CADENCE_ENV', detail)
        self.assertIn('CDS_LIC_FILE', detail)
        self.assertNotIn('TFGEN_CADENCE_ENV', cadence.failure_detail('boom', 1, ['*Error* boom']))

    def test_doctor_warns_when_no_cadence_environment(self):
        import flux_doctor
        report = []
        add = lambda group, status, check, detail='': report.append(dict(status=status, check=check, detail=detail))
        with patch.dict(os.environ, {'PATH': os.defpath, 'FLUX_SITE_SEARCH': 'no'}, clear=True), patch.object(runtime_config, 'CONFIG_ROOT', self.dir), \
                patch.object(runtime_config, 'DEFAULT_CADENCE_ENV', None), \
                patch.object(runtime_config, 'discover_source_process', return_value=None), \
                patch('shutil.which', return_value=None):
            flux_doctor._native_checks(add)
        row = [r for r in report if r['check'] == 'Cadence environment / license']
        self.assertTrue(row and row[0]['status'] == 'WARN' and 'CDS_LIC_FILE' in row[0]['detail'])
        report.clear()
        with patch.dict(os.environ, {'PATH': os.defpath, 'CDS_LIC_FILE': '5280@x'}, clear=True), patch.object(runtime_config, 'CONFIG_ROOT', self.dir), \
                patch.object(runtime_config, 'DEFAULT_CADENCE_ENV', None), \
                patch.object(runtime_config, 'discover_source_process', return_value=None), \
                patch('shutil.which', return_value=None):
            flux_doctor._native_checks(add)
        self.assertFalse([r for r in report if r['check'] == 'Cadence environment / license'])


if __name__ == '__main__':
    unittest.main()
