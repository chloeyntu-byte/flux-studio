"""Detection of installations, license file and workspaces; everything in temporary folders."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import runtime_config
import site_detect


class SiteDetectTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.cadence = self.root / 'cadence'
        self.env = {'PATH': str(self.root / 'nothing'), 'XDG_CONFIG_HOME': str(self.root / 'config')}
        for target, value in (('PREFIXES', (str(self.cadence),)),):
            change = patch.object(site_detect, target, value)
            change.start()
            self.addCleanup(change.stop)

    def tool(self, folder, name='virtuoso', where='tools/dfII/bin', mode=0o755):
        path = self.cadence / folder / where / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\n')
        path.chmod(mode)
        path.parent.chmod(0o755)
        return str(path)

    def test_newest_installation_first(self):
        old, new = self.tool('IC618'), self.tool('IC231')
        self.tool('ICADVM201')
        self.assertEqual([p for p, _ in site_detect.installations('virtuoso', self.env)][:2], [new, old])

    def test_installation_of_the_workspace_mapping_wins(self):
        self.tool('IC231')
        used = self.tool('IC617')
        mapping = self.root / 'cds.lib'
        mapping.write_text('SOFTINCLUDE {}/share/cdssetup/dfII/cds.lib\nDEFINE mine ./mine\n'.format(self.cadence / 'IC617'))
        found = site_detect.installations('virtuoso', self.env, mapping)
        self.assertEqual(found[0], (used, 'cds.lib of the workspace'))

    def test_install_variable_and_sibling_tools(self):
        path = self.tool('IC618')
        spectre = self.tool('SPECTRE211', 'spectre', 'tools/bin')
        with patch.object(site_detect, 'PREFIXES', ()):
            self.assertEqual(site_detect.installations('virtuoso', self.env), [])
            self.assertEqual(site_detect.installations('virtuoso', dict(self.env, CDSHOME=str(self.cadence / 'IC618')))[0][0], path)
            beside = dict(self.env, PATH=os.path.dirname(path))
            self.assertEqual(site_detect.installations('spectre', beside), [(spectre, 'beside virtuoso')])

    def test_replaceable_program_and_switch_off(self):
        self.tool('IC618', mode=0o777)
        self.assertEqual(site_detect.installations('virtuoso', self.env), [])
        self.tool('IC231')
        self.assertEqual(site_detect.installations('virtuoso', dict(self.env, FLUX_SITE_SEARCH='no')), [])

    def test_license_file_only_when_none_is_configured(self):
        path = self.tool('IC618')
        self.assertIsNone(site_detect.license_file(path, self.env))
        lic = self.cadence / 'license' / 'license.dat'
        lic.parent.mkdir()
        lic.write_text('x')
        self.assertEqual(site_detect.license_file(path, self.env), str(lic))
        self.assertIsNone(site_detect.license_file(path, dict(self.env, CDS_LIC_FILE='5280@host')))

    def test_recent_libraries(self):
        rows = []
        for name in ('one', 'two'):
            folder = self.root / name
            folder.mkdir()
            (folder / 'cds.lib').write_text('')
            rows.append((str(folder), str(folder / 'cds.lib'), 'lib_' + name))
            self.assertTrue(site_detect.remember(*rows[-1], environ=self.env))
        site_detect.remember(*rows[0], environ=self.env)
        self.assertEqual([row['library'] for row in site_detect.recent(self.env)], ['lib_one', 'lib_two'])
        (self.root / 'two' / 'cds.lib').unlink()
        self.assertEqual([row['library'] for row in site_detect.recent(self.env)], ['lib_one'])
        site_detect.recent_file(self.env).write_text('not json')
        self.assertEqual(site_detect.recent(self.env), [])

    def test_runtime_uses_the_found_installation_and_license(self):
        path = self.tool('IC618')
        (self.cadence / 'license').mkdir()
        (self.cadence / 'license' / 'license.dat').write_text('x')
        workspace = self.root / 'work'
        workspace.mkdir()
        workspace.chmod(0o755)
        (workspace / 'cds.lib').write_text('')
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(runtime_config, 'discover_source_process', return_value=None), \
                patch.object(runtime_config, 'strict_path_problem', return_value=None), \
                patch.object(runtime_config, 'cadence_env_file', return_value=None):
            snapshot = runtime_config.discover_runtime(workspace=str(workspace))
        self.assertEqual(snapshot['virtuoso'], path)
        self.assertEqual(snapshot['source'], 'usual installation folder')
        self.assertTrue(snapshot['environment']['CDS_LIC_FILE'].endswith('license/license.dat'))
        self.assertNotIn('license_file', runtime_config.public_runtime(snapshot))


if __name__ == '__main__':
    unittest.main()
