"""Sweep page "Fit parametric model": availability, command line, process guess and detached launch."""
import copy
import json
import os
from pathlib import Path
import queue
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import emx_campaign
import emx_page
from emx_page import fmp_app_path, fmp_app_problem, fmp_command, fmp_environment, launch_fmp


def executable(directory, name='fmp-app', body='#!/bin/sh\necho "args:$*"\necho "home:${PYTHONHOME-unset}"\n'):
    path = Path(directory) / name
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


# name patterns of an installation (edition_data.json, key fitter_process), invented
FITTER_PROCESS = mock.patch.object(emx_campaign.edition_data, 'get', lambda key: dict(
    process_a='proca', process_b='procb') if key == 'fitter_process' else None)


class LaunchContractTests(unittest.TestCase):
    def test_path_from_environment_or_default(self):
        # a temporary Flux folder with its own (initially empty) siblings: the machine's real ones are never read
        with tempfile.TemporaryDirectory(prefix='flux_launch_') as tmp, \
                mock.patch.object(emx_page, '__file__', str(Path(tmp) / 'flux' / 'emx_page.py')):
            self.assertEqual(fmp_app_path({}), '')
            self.assertEqual(fmp_app_path({'FMP_APP': '  '}), '')
            sibling = Path(tmp) / 'fmp' / 'scripts' / 'fmp-app'
            sibling.parent.mkdir(parents=True)
            sibling.write_text('#!/bin/sh\n')
            self.assertEqual(fmp_app_path({}), str(sibling))
            self.assertEqual(fmp_app_path({'FMP_APP': '  '}), str(sibling))
            bundled = Path(tmp) / 'flux' / 'fmp' / 'scripts' / 'fmp-app'          # the copy inside Flux comes first
            bundled.parent.mkdir(parents=True)
            bundled.write_text('#!/bin/sh\n')
            self.assertEqual(fmp_app_path({}), str(bundled))
        self.assertEqual(fmp_app_path({'FMP_APP': '/opt/x/fmp-app'}), '/opt/x/fmp-app')

    def test_bare_command_name_is_resolved_on_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher = Path(executable(tmp))
            resolved = fmp_app_path({'FMP_APP': launcher.name, 'PATH': tmp})
            self.assertEqual(resolved, str(launcher.resolve()))
            self.assertIsNone(fmp_app_problem(resolved))
            self.assertIn('not found', fmp_app_problem(fmp_app_path({'FMP_APP': 'no-such-fmp-app', 'PATH': tmp})))

    def test_missing_or_non_executable_launcher_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn('not found', fmp_app_problem(str(Path(tmp) / 'absent')))
            plain = Path(tmp) / 'plain'
            plain.write_text('x')
            plain.chmod(0o644)
            if os.geteuid() != 0:
                self.assertIn('not executable', fmp_app_problem(str(plain)))
            self.assertIn('not executable', fmp_app_problem(tmp))
            self.assertIsNone(fmp_app_problem(executable(tmp)))
        self.assertIn('not set', fmp_app_problem(''))

    @FITTER_PROCESS
    def test_command_line_and_process_inference(self):
        self.assertEqual(fmp_command('/x/fmp-app', '/c', 'procA_rf'), ['/x/fmp-app', '/c', '--from-flux', '--process', 'process_a'])
        self.assertEqual(fmp_command('/x/fmp-app', '/c', 'procB'), ['/x/fmp-app', '/c', '--from-flux', '--process', 'process_b'])
        for unclear in ('other_rf', 'gpdk045', '', None):
            self.assertEqual(fmp_command('/x/fmp-app', '/c', unclear), ['/x/fmp-app', '/c', '--from-flux'])

    def test_environment_drops_flux_interpreter_overrides(self):
        env = fmp_environment({'PATH': '/bin', 'PYTHONHOME': '/flux/python', 'PYTHONPATH': '/x', 'LD_LIBRARY_PATH': '/cds',
                               'TCL_LIBRARY': '/t', 'DISPLAY': ':93'})
        self.assertEqual(env, {'PATH': '/bin', 'DISPLAY': ':93', 'FMP_FLUX_ROOT': str(Path(emx_page.__file__).resolve().parent),
                               'FMP_DEFAULT_PYTHON': sys.executable})
        self.assertEqual(fmp_environment({'FMP_FLUX_ROOT': '/other'})['FMP_FLUX_ROOT'], '/other')

    @FITTER_PROCESS
    def test_detached_launch_logs_into_campaign_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = executable(tmp, body='#!/bin/sh\necho "args:$*"\necho "home:${PYTHONHOME-unset}"\nps -o sid= -p $$\n')
            camp = Path(tmp) / 'camp'
            camp.mkdir()
            with mock.patch.dict(os.environ, {'PYTHONHOME': '/flux/python'}):
                process, log, argv = launch_fmp(app, camp, 'procA_rf')
            self.assertEqual(process.wait(10), 0)
            self.assertEqual(log.parent, camp)
            text = log.read_text()
            self.assertIn('args:%s --from-flux --process process_a' % camp, text)
            self.assertIn('home:unset', text)
            sid = int(text.strip().splitlines()[-1])
            self.assertEqual(sid, process.pid)       # start_new_session
            self.assertNotEqual(sid, os.getsid(0))

    def test_popen_options(self):
        calls = []

        def popen(argv, **kwargs):
            calls.append((argv, kwargs))
            return SimpleNamespace(poll=lambda: None)
        with tempfile.TemporaryDirectory() as tmp:
            launch_fmp('/x/fmp-app', tmp, None, popen=popen)
        argv, kwargs = calls[0]
        self.assertEqual(argv, ['/x/fmp-app', tmp, '--from-flux'])
        self.assertTrue(kwargs['start_new_session'])
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['stderr'], subprocess.STDOUT)
        self.assertEqual(kwargs['cwd'], tmp)


class LauncherConfigTests(unittest.TestCase):
    SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'select_python.sh'

    def test_flux_config_fmp_app_is_whitelisted_and_anchored_like_a_command(self):
        with tempfile.TemporaryDirectory(prefix='flux config ') as tmp:
            root = Path(tmp) / 'project'; root.mkdir()
            cmd = ['bash', '-c', 'source "$1"; tfgen_load_config "$2" || exit; printf "%s" "$FMP_APP"', 'cfg', str(self.SCRIPT), str(root)]
            env = {k: v for k, v in os.environ.items() if not k.startswith('TFGEN_') and k != 'FMP_APP'}
            for value, expected in (('../modelpack/scripts/fmp-app', str(root / '../modelpack/scripts/fmp-app')),
                                    ('fmp-app', 'fmp-app'), ('/opt/fmp/fmp-app', '/opt/fmp/fmp-app')):
                (root / 'flux_config.sh').write_text('export FMP_APP="%s"\n' % value, encoding='utf-8')
                out = subprocess.run(cmd, cwd=tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
                self.assertEqual(out.stdout, expected)
            example = (self.SCRIPT.parents[1] / 'examples/flux_config.sh').read_text()
            self.assertIn('FMP_APP', example)


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires private Tk display')
class FitButtonTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.tk = tk
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = executable(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {'FMP_APP': self.app})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.root = tk.Tk()
        self.current = dict(design=dict(model='differential_inductor', library='LIB', cell='base'),
                            fields=[dict(name='width', label='Width', type='float', current=2, min=1, max=10)])
        self.page = emx_page.EMXPage(self.root, lambda: copy.deepcopy(self.current))
        self.page.pack(fill='both', expand=True)
        self.page._queue_hydration = lambda ident, signature: None
        self.camp = Path(self.tmp.name) / 'camp'
        self.camp.mkdir()
        (self.camp / 'campaign.json').write_text(json.dumps(dict(schema='flux.emx.campaign.v1')))
        self.page.campaign = SimpleNamespace(source=dict(identity=dict(technology='procB')), config=dict(mode='sweep'),
                                             run_id='fake', is_running=False, events=queue.Queue(), output_dir=str(self.camp))
        self.root.update()

    def tearDown(self):
        self.page.destroy()
        self.root.destroy()

    def rows(self, completed, failed=0):
        self.page.rows = {}
        for index in range(completed + failed):
            ident = 'c%05d' % index
            self.page.rows[ident] = dict(id=ident, status='completed' if index < completed else 'failed')
        self.page._update_fmp_button()

    def test_button_needs_one_completed_candidate(self):
        self.assertEqual(self.page.fmp_btn.cget('text'), 'Fit parametric model')
        self.rows(0, 3)
        self.assertEqual(str(self.page.fmp_btn['state']), 'disabled')
        self.assertIn('completed', self.page.fmp_note.get())
        self.rows(1)
        self.assertEqual(str(self.page.fmp_btn['state']), 'normal')
        self.assertEqual(self.page.fmp_note.get(), '')

    def test_missing_launcher_greys_out_with_reason(self):
        self.rows(6)
        with mock.patch.dict(os.environ, {'FMP_APP': str(Path(self.tmp.name) / 'missing-fmp')}):
            self.page._update_fmp_button()
            self.assertEqual(str(self.page.fmp_btn['state']), 'disabled')
            self.assertIn('missing-fmp', self.page.fmp_note.get())

    def test_few_points_ask_and_cancel_does_not_launch(self):
        self.rows(3)
        with mock.patch('emx_page.messagebox.askokcancel', return_value=False) as ask, \
                mock.patch('emx_page.launch_fmp') as launch:
            self.page.fit_parametric_model()
        self.assertIn('Few points', ask.call_args[0][1])
        self.assertIn('Few points', ask.call_args[0][1])
        launch.assert_not_called()

    def test_confirmed_launch_uses_campaign_dir_and_technology(self):
        self.rows(2, 1)
        process = SimpleNamespace(poll=lambda: None)
        with mock.patch('emx_page.messagebox.askokcancel', return_value=True), \
                mock.patch('emx_page.launch_fmp', return_value=(process, self.camp / 'x.log', ['a'])) as launch:
            self.page.fit_parametric_model()
        launch.assert_called_once_with(self.app, self.camp, 'procB')
        self.assertIn(process, self.page._fmp_processes)

    def test_enough_points_launch_without_prompt_and_running_campaign_prompts(self):
        self.rows(6)
        process = SimpleNamespace(poll=lambda: None)
        with mock.patch('emx_page.messagebox.askokcancel') as ask, \
                mock.patch('emx_page.launch_fmp', return_value=(process, self.camp / 'x.log', ['a'])) as launch:
            self.page.fit_parametric_model()
            ask.assert_not_called()
            launch.assert_called_once()
            self.page.campaign.is_running = True
            ask.return_value = True
            self.page.fit_parametric_model()
            self.assertIn('still running', ask.call_args[0][1])
        self.page.campaign.is_running = False

    def test_launch_and_early_exit_failures_are_reported(self):
        self.rows(6)
        with mock.patch('emx_page.launch_fmp', side_effect=OSError('exec format error')), \
                mock.patch('emx_page.messagebox.showerror') as error:
            self.page.fit_parametric_model()
        self.assertIn('exec format error', error.call_args[0][1])
        log = self.camp / 'fmp.log'
        log.write_text('usage: fmp-app\nfmp-app: error: unrecognized arguments: --from-flux\n')
        process = SimpleNamespace(poll=lambda: 2)
        self.page._fmp_processes.append(process)
        with mock.patch('emx_page.messagebox.showerror') as error:
            self.page._check_fmp(process, log)
        self.assertIn('unrecognized arguments', error.call_args[0][1])
        self.assertNotIn(process, self.page._fmp_processes)
        with mock.patch('emx_page.messagebox.showerror') as error:
            self.page._check_fmp(SimpleNamespace(poll=lambda: 0), log)
            self.page._check_fmp(SimpleNamespace(poll=lambda: None), log)
        error.assert_not_called()

    def test_the_refresh_leaves_the_entry_under_the_pointer(self):
        self.rows(6)
        self.page._update_fmp_button()
        self.page.more_menu.activate(self.page.fmp_btn.index)
        self.page._update_video_button()                 # runs ten times a second while the menu is open
        self.assertEqual(self.page.more_menu.index('active'), self.page.fmp_btn.index)

    def test_new_results_drop_only_charts_of_the_other_run_type(self):
        for spec in (dict(mode='sweep', x='@frequency', y='L'), dict(mode='sweep', x='width', y='L', y_frequency_hz=1e9)):
            self.page._new_chart(spec)
        self.page._drop_foreign_charts(dict(mode='optimize'))
        self.assertEqual([chart['spec']['x'] for chart in self.page.charts], ['@frequency'])

    def test_a_failure_names_its_reason(self):
        row = dict(id='c1', status='failed', error='EMX emx failed; exit 1. Last output: emx: ports A and B on one edge See /r/solver.log.')
        with mock.patch.object(self.page, '_history_save'), mock.patch.object(self.page, '_history_line', {}, create=True):
            self.page.campaign.run_id = 'r'
            self.page._event(dict(type='complete', run_id='r', status='failed', rows=[row], counts=dict(failed=1), output_dir='/r'))
        self.assertIn('failed · emx: ports A and B on one edge · 0 completed', self.page.status.get())
        self.assertEqual(self.page.results.set('c1', 'status'), 'failed: emx: ports A and B on one edge')

    def test_real_campaign_planned_count(self):
        self.rows(5)
        self.page.campaign = SimpleNamespace(space=SimpleNamespace(size=12), _optimizer=None, output_dir=str(self.camp),
                                             is_running=False, source={}, config=dict(mode='sweep'))
        self.assertEqual(self.page._planned_count(), 12)
        self.page.campaign._optimizer = SimpleNamespace(population=4, generations=2)
        self.assertEqual(self.page._planned_count(), 8)


if __name__ == '__main__':
    unittest.main()
