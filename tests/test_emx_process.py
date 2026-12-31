"""Where the EMX process file of a run comes from: the fixed order, what is recorded, and that nothing else changes."""
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import em_solver
import emx_process
import flux_api
import flux_cli


class Fixture(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.config = str(self.root / 'emxconfig.il')
        self.site_file({})

    def site_file(self, folders):
        path = self.root / 'flux_site.json'
        path.write_text(json.dumps({'emx_process_folders': folders}))
        change = mock.patch.object(em_solver, 'SITE_FILE', path)
        change.start()
        self.addCleanup(change.stop)

    def proc(self, name, text='conductor 1 1e7 m9\n'):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return str(path)

    def entry(self, folder, name):
        return dict(config=self.config, base=str(self.root), folder=folder, name=name)


class SearchTests(Fixture):
    def test_the_users_file_comes_first_and_a_missing_one_is_an_error(self):
        mine, named = self.proc('mine/a.proc'), self.proc('pdk/b.proc')
        found = emx_process.find('T1', mine, 'EMX setting process_file', association=self.entry('pdk', 'b.proc'))
        self.assertEqual((found['record']['path'], found['record']['source'], found['record']['found_by']),
                         (mine, 'user', 'EMX setting process_file'))
        self.assertEqual([row['path'] for row in found['record']['candidates']], [named])
        with self.assertRaisesRegex(emx_process.ProcessMissing, 'gone.proc'):
            emx_process.find('T1', str(self.root / 'gone.proc'), association=self.entry('pdk', 'b.proc'))

    def test_the_configuration_entry_comes_before_the_site_folders(self):
        named, other = self.proc('pdk/b.proc'), self.proc('site/c.proc')
        self.site_file({'T1': [str(self.root / 'site')]})
        found = emx_process.find('T1', association=self.entry('pdk', 'b.proc'))['record']
        self.assertEqual((found['path'], found['source']), (named, 'auto'))
        self.assertIn('emxconfig.il entry T1', found['found_by'])
        self.assertEqual([row['path'] for row in found['candidates']], [other])

    def test_a_missing_configured_file_continues_to_the_site_folders(self):
        wanted = self.proc('site/c.proc')
        (self.root / 'empty').mkdir()
        self.site_file({'T1': [str(self.root / 'absent'), str(self.root / 'empty'), str(self.root / 'site')]})
        found = emx_process.find('T1', association=self.entry('pdk', 'validated.proc'))
        self.assertEqual(found['record']['path'], wanted)
        self.assertIn('site folder', found['record']['found_by'])
        self.assertIn('does not exist', found['searched'][0])
        self.assertEqual(len(found['searched']), 4)

    def test_several_files_in_a_folder(self):
        first, second = self.proc('site/a.proc'), self.proc('site/b.proc')
        self.site_file({'T1': str(self.root / 'site')})                          # one folder may stand alone
        self.assertEqual(emx_process.find('T1')['record']['path'], first)
        status = self.root / 'site' / 'STATUS.json'
        status.write_text(json.dumps({'approved_default': 'b.proc'}))
        found = emx_process.find('T1')['record']
        self.assertEqual((found['path'], [row['path'] for row in found['candidates']]), (second, [first]))
        self.assertIn('approved_default', found['found_by'])
        status.write_text(json.dumps({'approved_default': 'absent.proc'}))
        self.assertEqual(emx_process.find('T1')['record']['path'], first)

    def test_another_technology_is_never_used_and_every_place_is_named(self):
        self.proc('site/a.proc')
        self.site_file({'T1': [str(self.root / 'site')]})
        with self.assertRaises(emx_process.ProcessNotFound) as caught:
            emx_process.find('T2', association=dict(config=self.config, problem=None, folder=None, name=None))
        self.assertEqual(len(caught.exception.searched), 2)
        for place in ('emxconfig.il', 'no folder listed for T2'):
            self.assertIn(place, str(caught.exception))
        with self.assertRaises(emx_process.ProcessNotFound):
            emx_process.find('t1')

    def test_approval_marks_are_recorded_and_decide_nothing(self):
        path = self.proc('site/a.proc')
        (self.root / 'site' / 'CANDIDATE.json').write_text(json.dumps(
            {'candidate': '/elsewhere/a.proc', 'status': 'NOT_APPROVED_AS_DEFAULT', 'warning': 'Trial only.'}))
        self.site_file({'T1': [str(self.root / 'site')]})
        found = emx_process.find('T1')['record']
        self.assertEqual((found['path'], found['status'], found['note']), (path, 'NOT_APPROVED_AS_DEFAULT', 'Trial only.'))
        other = self.proc('site/0.proc')                                          # the mark names a.proc only
        self.assertEqual((emx_process.find('T1')['record']['path'], emx_process.find('T1')['record']['status']), (other, None))

    def test_a_file_the_window_found_stays_automatic(self):
        path = self.proc('site/a.proc')
        self.site_file({'T1': [str(self.root / 'site')]})
        shown = dict(path=path, source='auto', found_by='site folder')
        self.assertEqual(emx_process.find('T1', shown=shown)['record']['source'], 'auto')
        os.unlink(path)
        later = self.proc('site/b.proc')
        self.assertEqual(emx_process.find('T1', shown=shown)['record']['path'], later)

    def test_no_site_list_is_shipped_in_the_public_edition(self):
        self.assertEqual(emx_process.site_folders('T1', {}), [])
        with self.assertLogs('flux.emx', 'WARNING'):
            self.assertEqual(emx_process.site_folders('T1', {'emx_process_folders': ['x']}), [])


class QueryTests(Fixture):
    """flux_cli.py process-file: files only, no EMX program."""

    def query(self, *argv):
        output = io.StringIO()
        keep = {k: v for k, v in os.environ.items() if not k.startswith(('TFGEN_', 'EMX_'))}
        with mock.patch.dict(os.environ, keep, clear=True), mock.patch('emx_adapter.probe_emx', side_effect=AssertionError('started EMX')), \
                redirect_stdout(output):
            code = flux_cli.main(['process-file', '--workspace', str(self.root), '--json'] + list(argv))
        return code, json.loads(output.getvalue())

    def test_exit_codes_and_places(self):
        path = self.proc('site/a.proc')
        self.site_file({'T1': [str(self.root / 'site')]})
        code, data = self.query('--technology', 'T1')
        self.assertEqual((code, data['ok'], data['schema'], data['process']['path']), (0, True, 'flux.emx.process.v1', path))
        self.assertEqual(set(data['process']), {'path', 'sha256', 'source', 'found_by', 'candidates', 'status', 'note'})
        code, data = self.query('--technology', 'T2')
        self.assertEqual((code, data['process'], data['errors'][0]['code']), (1, None, 'process_not_found'))
        self.assertTrue(any('T2' in line for line in data['searched']))
        code, data = self.query('--technology', 'T1', '--process-file', str(self.root / 'gone.proc'))
        self.assertEqual((code, data['errors'][0]['code']), (2, 'process_missing'))
        self.assertIn('process_file', flux_api.describe()['schemas'])


if __name__ == '__main__':
    unittest.main()
