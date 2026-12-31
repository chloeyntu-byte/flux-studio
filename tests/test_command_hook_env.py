"""The command wrapper runs in the caller's environment, its queue does not use up a command's time limit, and a batch
that fails or stalls says why.  Fake executables only."""
import json
import os
from pathlib import Path
import pwd
import tempfile
import threading
import time
import unittest
from unittest import mock

import cadence
import command_hook
import emx_adapter
import emx_campaign
import nport_checks
import runtime_config
from _vendor.vco_shared.edautil import nograph_display


class Hook(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.dir = Path(holder.name).resolve()
        self.dir.chmod(0o755)
        self.addCleanup(command_hook.configure, command_hook.configure(None))
        change = mock.patch.dict(os.environ, {'TFGEN_ALLOW_ROOT': '1'})
        change.start()
        self.addCleanup(change.stop)
        os.environ.pop(nograph_display.ENV, None)
        os.environ.pop(nograph_display.OPT_OUT, None)
        display = mock.patch.object(nograph_display, 'display', return_value=':4242')       # no real X server
        self.display = display.start()
        self.addCleanup(display.stop)
        for key in list(os.environ):
            if key.startswith('TFGEN_ORIGINAL_') or key in ('TFGEN_CAPTURED_LD_LIBRARY_PATH', command_hook.ENV):
                del os.environ[key]
        (self.dir / 'cds.lib').write_text('x\n')

    def script(self, name, text):
        path = self.dir / name
        path.write_text(text)
        path.chmod(0o755)
        return str(path)

    def wrapper(self, before=''):
        """A prefix that records the environment it runs in, then starts the command."""
        dump = ''.join('printf "%%s=%%s\\n" %s "${%s-<unset>}"\n' % (key, key) for key in sorted(runtime_config.ENVIRONMENT_KEYS))
        return self.script('prefix.sh', '#!/bin/sh\n{\n%s} > %s/prefix.env\n%s\nexec "$@"\n' % (dump, self.dir, before))

    def prefix_saw(self):
        return dict(line.split('=', 1) for line in (self.dir / 'prefix.env').read_text().splitlines())

    def runtime(self, environment=None, virtuoso='/bin/true'):
        return dict(workspace=str(self.dir), cds_lib=str(self.dir / 'cds.lib'), virtuoso=virtuoso, env_file=None,
                    user=pwd.getpwuid(os.geteuid()).pw_name, helper_dirs=[], environment=environment or {})

    def stage(self, argv, runtime, timeout=30, stage='stream', cancel=None):
        run_dir = self.dir / ('run%d' % len(list(self.dir.glob('run*'))))
        run_dir.mkdir()
        job = dict(inputs={}, stages=[], run_dir=str(run_dir))
        try:
            emx_adapter._run_stage(job, stage, argv, runtime, timeout, cancel)
        finally:
            self.record = job['stages'][0]
        return job


class EnvironmentTests(Hook):
    NATIVE = {'LD_LIBRARY_PATH': '/native/lib::/native two', 'LD_PRELOAD': '', 'PYTHONHOME': None, 'PYTHONPATH': '/native py$HOME',
              'CDSHOME': '/native/IC', 'PATH': '/native/bin:' + os.defpath}

    def check(self, seen, caller):
        prefix = self.prefix_saw()
        for key in runtime_config.ENVIRONMENT_KEYS:
            self.assertEqual(prefix[key], caller.get(key, '<unset>'), 'prefix ' + key)
        for key, value in self.NATIVE.items():
            self.assertEqual(seen[key], value, 'command ' + key)

    def test_stage_prefix_has_the_callers_environment_and_the_command_the_native_one(self):
        command_hook.configure([self.wrapper()])
        with mock.patch.dict(os.environ, {'LD_LIBRARY_PATH': '/caller/lib', 'PYTHONHOME': '/caller/py', 'TCL_LIBRARY': '/caller/tcl'}):
            os.environ.pop('PYTHONPATH', None)
            caller = dict(os.environ)
            out = self.dir / 'seen.json'
            show = [self.script('show.sh', '#!/bin/sh\nenv -0 > %s\n' % out)]
            self.stage(show, self.runtime(self.NATIVE))
            values = dict(item.split('=', 1) for item in out.read_text().split('\0') if '=' in item)
        self.check({key: values.get(key) for key in self.NATIVE}, caller)
        self.assertNotIn('TCL_LIBRARY', values)
        self.assertFalse([key for key in values if key.startswith(command_hook.HELD)])

    def test_virtuoso_batch(self):
        command_hook.configure([self.wrapper()])
        out = self.dir / 'seen'
        tool = self.script('virtuoso', '#!/bin/sh\nenv -0 > %s\necho TFGEN_SUCCESS\n' % out)
        (self.dir / 'job').mkdir()
        with mock.patch.dict(os.environ, {'LD_LIBRARY_PATH': '/caller/lib', 'PYTHONHOME': '/caller/py'}):
            caller = dict(os.environ)
            cadence.run_skill('t\n', str(self.dir), self.dir / 'job', runtime=self.runtime(self.NATIVE, tool))
        values = dict(item.split('=', 1) for item in out.read_text().split('\0') if '=' in item)
        self.check({key: values.get(key) for key in self.NATIVE}, caller)

    def test_values_are_not_on_the_command_line(self):
        command_hook.configure([self.wrapper()])
        command, environment = emx_adapter._native_command(['emx'], self.runtime(self.NATIVE))
        self.assertNotIn('/native', ' '.join(command))
        self.assertEqual(environment[command_hook.HELD + 'PYTHONPATH'], 'x/native py$HOME')
        self.assertEqual(environment[command_hook.HELD + 'LD_PRELOAD'], 'x')

    def test_without_a_wrapper_the_environment_is_the_native_one(self):
        environment = emx_adapter._native_command(['emx'], self.runtime(self.NATIVE))[1]
        self.assertEqual(environment['LD_LIBRARY_PATH'], self.NATIVE['LD_LIBRARY_PATH'])
        self.assertNotIn('PYTHONHOME', environment)
        self.assertFalse([key for key in environment if key.startswith(command_hook.HELD)])

    def test_gui_interpreter_values_do_not_reach_the_prefix(self):
        command_hook.configure([self.wrapper()])
        gui = {'TFGEN_ORIGINAL_PYTHON_ENV_READY': '1', 'LD_LIBRARY_PATH': '/gui/lib', 'PYTHONHOME': '/gui/py'}
        for key in runtime_config.NATIVE_ISOLATION_KEYS:
            gui['TFGEN_ORIGINAL_' + key + '_SET'] = '0'
        gui.update(TFGEN_ORIGINAL_LD_LIBRARY_PATH_SET='1', TFGEN_ORIGINAL_LD_LIBRARY_PATH='/caller/lib')
        with mock.patch.dict(os.environ, gui):
            environment = emx_adapter._native_command(['emx'], self.runtime(self.NATIVE))[1]
        self.assertEqual(environment['LD_LIBRARY_PATH'], '/caller/lib')
        self.assertNotIn('PYTHONHOME', environment)

    def test_spectre(self):
        command_hook.configure([self.wrapper()])
        out = self.dir / 'seen'
        tool = self.script('spectre', '#!/bin/sh\nenv -0 > %s\n' % out)
        with mock.patch.dict(os.environ, {'TFGEN_SPECTRE': tool, 'LD_LIBRARY_PATH': '/caller/lib'}), \
                mock.patch.object(nport_checks, 'cadence_env', return_value=None):
            nport_checks.spectre_q(self.dir / 'x.snp', ['a', 'b'], ('a', 'b'), [], [1.0], self.dir / 'sp')
        self.assertEqual(self.prefix_saw()['LD_LIBRARY_PATH'], '/caller/lib')
        self.assertIn('LD_LIBRARY_PATH=/caller/lib\0', out.read_text())


class DisplayTests(Hook):
    """Every -nograph batch gets this process's own display; other commands none."""
    def batch(self):
        fake = self.script('virtuoso', '#!/bin/sh\necho "D=${CDS_NOGRAPH_DISPLAY-<unset>}"\n')
        return cadence.run_skill('t\n', self.dir, Path(tempfile.mkdtemp(dir=str(self.dir))), timeout=30, runtime=self.runtime(virtuoso=fake))

    def seen_by_stage(self, stage, *options):
        fake = self.script('tool', '#!/bin/sh\necho "D=${CDS_NOGRAPH_DISPLAY-<unset>}"\n')
        self.stage([fake] + list(options), self.runtime(), stage=stage)
        return Path(self.record['log']).read_text()

    def test_own_display(self):
        for wrapped in (False, True):
            if wrapped:
                command_hook.configure([self.wrapper()])
            self.assertIn('D=:4242', self.batch())
            self.assertIn('D=:4242', self.seen_by_stage('source', '-ocean', '-nograph'))

    def test_only_for_nograph_commands(self):
        self.assertIn('D=<unset>', self.seen_by_stage('stream'))
        self.display.assert_not_called()

    def test_the_callers_choice_is_kept(self):
        with mock.patch.dict(os.environ, {nograph_display.ENV: ':7'}):
            self.assertIn('D=:7', self.batch())
            self.assertIn('D=:7', self.seen_by_stage('source', '-nograph'))
        with mock.patch.dict(os.environ, {nograph_display.OPT_OUT: 'shared'}):
            self.assertIn('D=<unset>', self.batch())
        self.display.assert_not_called()


class TimeLimitTests(Hook):
    def test_queue_time_is_not_execution_time(self):
        command_hook.configure([self.wrapper('sleep 1.5')])
        self.stage(['/bin/true'], self.runtime(), timeout=1)
        self.assertEqual(self.record['status'], 'completed')
        self.assertGreater(self.record['wrapper_wait_seconds'], 1)
        (self.dir / 'job').mkdir()
        tool = self.script('virtuoso', '#!/bin/sh\necho TFGEN_SUCCESS\n')
        self.assertIn('TFGEN_SUCCESS', cadence.run_skill('t\n', str(self.dir), self.dir / 'job', timeout=1,
                                                         runtime=self.runtime(virtuoso=tool)))

    def test_the_command_itself_is_still_limited(self):
        command_hook.configure([self.wrapper()])
        with self.assertRaisesRegex(RuntimeError, 'timed_out.*Last output: .*working') as caught:
            self.stage(['/bin/sh', '-c', 'echo working; echo cancel; sleep 20'], self.runtime(), timeout=.5)
        self.assertEqual(emx_campaign.classify_failure('solver', str(caught.exception))['code'], 'timeout')

    def test_wrapper_that_never_starts_the_command(self):
        command_hook.configure([self.wrapper('sleep 20')])
        (self.dir / 'job').mkdir()
        with mock.patch.object(command_hook, 'QUEUE_LIMIT', .4):
            with self.assertRaises(command_hook.WrapperError):
                self.stage(['/bin/true'], self.runtime())
            self.assertEqual(self.record['status'], 'wrapper_timed_out')
            with self.assertRaises(command_hook.WrapperError):
                cadence.run_skill('t\n', str(self.dir), self.dir / 'job', runtime=self.runtime())

    def test_waiting_is_told_apart_from_running(self):
        command_hook.configure([self.wrapper('sleep 1.6')])
        told = []
        listener = lambda _dir, stage, state, wrapper: told.append((state, bool(wrapper)))
        emx_adapter.WAIT_LISTENERS.append(listener)
        self.addCleanup(emx_adapter.WAIT_LISTENERS.remove, listener)
        self.stage(['/bin/sleep', '.5'], self.runtime())
        self.assertEqual(told, [('queued', True), ('running', True)])

    def test_the_reason_of_a_failure_in_one_line(self):
        command_hook.configure([])
        with self.assertRaisesRegex(RuntimeError, 'failed; exit 1') as caught:
            self.stage(['/bin/sh', '-c', 'echo "/opt/x/emx: ports on the same edge, cancel"; exit 1'], self.runtime())
        row = dict(status='failed', error=str(caught.exception))
        self.assertEqual(emx_campaign.failure_text(row), 'emx: ports on the same edge, cancel')
        self.assertEqual(emx_campaign.classify_failure('solver', row['error'])['code'], 'solver_failed')
        row['error'] = str(command_hook.failure(['queue', 'lock'], 3, 'no lock emx'))
        self.assertEqual(emx_campaign.failure_text(row), 'never started: no lock emx')
        self.assertEqual(emx_campaign.failure_text(dict(status='completed')), '')

    def test_cancel_while_queued(self):
        command_hook.configure([self.wrapper('sleep 20')])
        cancel = threading.Event()
        threading.Timer(.4, cancel.set).start()
        began = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            self.stage(['/bin/true'], self.runtime(), cancel=cancel)
        self.assertLess(time.monotonic() - began, 8)

    def test_interrupted_batch_leaves_no_process(self):
        command_hook.configure([self.wrapper('echo $$ > %s/pid\nsleep 20' % self.dir)])
        (self.dir / 'job').mkdir()

        def interrupt(self_, timeout):
            if (self.dir / 'pid').exists() and (self.dir / 'pid').read_text().strip():
                raise KeyboardInterrupt
        with mock.patch.object(command_hook.StartClock, 'expired', interrupt), self.assertRaises(KeyboardInterrupt):
            cadence.run_skill('t\n', str(self.dir), self.dir / 'job', runtime=self.runtime())
        with self.assertRaises(ProcessLookupError):
            for _ in range(100):                    # killed members may still wait to be reaped on a busy host
                os.killpg(int((self.dir / 'pid').read_text()), 0)
                time.sleep(.1)


class BatchErrorTests(Hook):
    def test_job_is_loaded_by_a_driver_that_exits_on_an_error(self):
        (self.dir / 'job').mkdir()
        tool = self.script('virtuoso', '#!/bin/sh\nwhile [ "$1" != -restore ]; do shift; done\ncat "$2"\necho TFGEN_SUCCESS\n')
        output = cadence.run_skill('body\n', str(self.dir), self.dir / 'job', runtime=self.runtime(virtuoso=tool))
        self.assertIn('if(errset(load(%s) t) then exit(0) else exit(1))' % json.dumps(str(self.dir / 'job' / 'job.il')), output)
        self.assertEqual((self.dir / 'job' / 'job.il').read_text().splitlines()[-1], 'body')

    def test_first_error_is_reported(self):
        (self.dir / 'job').mkdir()
        tool = self.script('virtuoso', '#!/bin/sh\necho "Framework License (111) was checked out"; echo "*Error* cannot create: the cause"\nfor i in 1 2 3 4 5 6 7 8; do echo "*Error* later $i"; done\nexit 1\n')
        with self.assertRaisesRegex(RuntimeError, 'cannot create: the cause') as caught:
            cadence.run_skill('t\n', str(self.dir), self.dir / 'job', runtime=self.runtime(virtuoso=tool))
        self.assertNotIn(runtime_config.LICENSE_HINT, str(caught.exception))

    def test_timeout_quotes_the_error_and_the_last_lines(self):
        (self.dir / 'job').mkdir()
        tool = self.script('virtuoso', '#!/bin/sh\necho "*Error* the cause"\nfor i in 1 2 3 4 5 6; do echo "line $i"; done\nsleep 20\n')
        with self.assertRaisesRegex(RuntimeError, r'timed out after 1 s\. First error: \*Error\* the cause Last output: line 2 .* line 6\. See') as caught:
            cadence.run_skill('t\n', str(self.dir), self.dir / 'job', timeout=1, runtime=self.runtime(virtuoso=tool))
        self.assertEqual(emx_campaign.classify_failure('export', str(caught.exception))['code'], 'timeout')


class SourceProcessTests(unittest.TestCase):
    def discover(self, processes, workspace=None, parent=None):
        """``processes``: {pid: (uid, workspace)}; every other pid is no editor."""
        def process(pid):
            found = processes.get(int(pid))
            return found and dict(pid=int(pid), uid=found[0], executable='/ic/virtuoso', workspace=found[1], environment={})
        entries = [Path('/proc') / str(pid) for pid in processes]
        with mock.patch.object(runtime_config, '_process', process), \
                mock.patch.object(runtime_config.os, 'getppid', return_value=parent or 1), \
                mock.patch.object(runtime_config.os, 'getuid', return_value=0), \
                mock.patch.object(runtime_config.Path, 'iterdir', return_value=iter(entries)):
            found = runtime_config.discover_source_process(workspace)
        return found and found['pid']

    def test_only_an_editor_of_the_workspace_is_taken(self):
        self.assertIsNone(self.discover({71: (0, '/other')}, '/mine'))
        self.assertIsNone(self.discover({71: (1000, '/other')}, '/mine'))
        self.assertEqual(self.discover({71: (0, '/other'), 72: (1000, '/mine')}, '/mine'), 72)

    def test_without_a_workspace_never_another_users_editor(self):
        self.assertIsNone(self.discover({71: (1000, '/other')}))
        self.assertEqual(self.discover({71: (1000, '/other'), 72: (0, '/x')}), 72)
        self.assertIsNone(self.discover({71: (0, '/x'), 72: (0, '/y')}))

    def test_the_invoking_editor_always_counts(self):
        self.assertEqual(self.discover({71: (1000, '/other')}, '/mine', parent=71), 71)


if __name__ == '__main__':
    unittest.main()
