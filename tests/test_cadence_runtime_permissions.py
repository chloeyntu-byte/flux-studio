import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cadence
from native_access import NATIVE_USER, native_tempdir, require_reachable

@unittest.skipUnless(os.geteuid() == 0 and shutil.which('runuser'), 'requires root and runuser')
class NativeRuntimePermissions(unittest.TestCase):
    def setUp(self):
        try:
            self.user = pwd.getpwnam(NATIVE_USER)
        except KeyError:
            self.skipTest('native account unavailable')
        self.tmp = native_tempdir(self, self.user.pw_name, prefix='cadence-permissions-')
        self.root = Path(self.tmp.name)
        self.root.chmod(0o755)
        self.old_umask = os.umask(0o077)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.state.chmod(0o755)
        self.patches = [mock.patch.object(cadence, 'ROOT', self.root),
                        mock.patch.object(cadence, 'STATE_ROOT', self.state),
                        mock.patch.object(cadence, 'OWNER', self.user.pw_name),
                        mock.patch.object(cadence, 'ensure_runtime', return_value={})]
        for patch in self.patches: patch.start()

    def tearDown(self):
        for patch in reversed(self.patches): patch.stop()
        os.umask(self.old_umask)
        self.tmp.cleanup()

    def test_fresh_runtime_is_private_to_native_user_and_source_readable(self):
        job = cadence.job_dir('technology')
        # root running the tools as another account: the level stays root's (0755), only the job is the account's
        self.assertEqual((self.root / 'runtime').stat().st_uid, 0)
        self.assertEqual(stat.S_IMODE((self.root / 'runtime').stat().st_mode), 0o755)
        self.assertEqual(job.stat().st_uid, self.user.pw_uid)
        self.assertEqual(stat.S_IMODE(job.stat().st_mode), 0o700)
        source = job / 'job.il'
        source.write_text('printf("TFGEN_PDK_SUCCESS\\n")\n')
        source.chmod(0o644)
        result = subprocess.run(['runuser','-u',self.user.pw_name,'--','/usr/bin/test','-r',str(source)])
        self.assertEqual(result.returncode, 0)

    def test_existing_root_private_runtime_unchanged_and_skipped(self):
        path = self.root / 'runtime'
        path.mkdir(mode=0o700)
        before = path.stat()
        job = cadence.job_dir('technology')
        location = json.loads((job / 'job-location.json').read_text())
        self.assertEqual(location['used'], 'state directory')
        self.assertRegex(location['skipped'][0]['reason'], 'cannot (use|traverse) existing directory|mode 0755')
        after = path.stat()
        self.assertEqual((before.st_uid,before.st_gid,stat.S_IMODE(before.st_mode)),
                         (after.st_uid,after.st_gid,stat.S_IMODE(after.st_mode)))
        self.assertEqual(list(path.iterdir()), [])

    def test_runtime_symlink_skipped_without_touching_target(self):
        target = self.root / 'target'
        target.mkdir(mode=0o755)
        before = target.stat()
        (self.root / 'runtime').symlink_to(target, target_is_directory=True)
        job = cadence.job_dir('technology')
        location = json.loads((job / 'job-location.json').read_text())
        self.assertIn('real directory, not a symlink', location['skipped'][0]['reason'])
        after = target.stat()
        self.assertEqual((before.st_uid, before.st_mode), (after.st_uid, after.st_mode))
        self.assertEqual(list(target.iterdir()), [])

    def test_nonroot_native_user_creates_own_runtime(self):
        # The native account imports cadence.py from the source tree.
        require_reachable(self, Path(cadence.__file__).resolve().parent, self.user.pw_name)
        os.chown(self.root, self.user.pw_uid, self.user.pw_gid)
        code = ('from pathlib import Path;import cadence;'
                'cadence.ROOT=Path(%r);cadence.OWNER=%r;cadence.ensure_runtime=lambda: {};'
                'p=cadence.job_dir("native");print(p)' % (str(self.root),self.user.pw_name))
        environment = {'PYTHONPATH': str(Path(cadence.__file__).resolve().parent), 'PATH': os.defpath}
        result = subprocess.run([shutil.which('runuser'),'-u',self.user.pw_name,'--',sys.executable,'-c',code],
                                env=environment, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = Path(result.stdout.strip())
        self.assertEqual(path.stat().st_uid,self.user.pw_uid)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o700)

if __name__ == '__main__': unittest.main()


@unittest.skipUnless(os.geteuid() == 0 and shutil.which('runuser', path='/usr/sbin:/sbin'), 'requires root and runuser')
class SkillChildUmask(unittest.TestCase):
    def test_cells_made_by_the_child_are_readable_despite_a_private_launcher_umask(self):
        import pwd, stat, tempfile, shutil
        import cadence
        base = tempfile.mkdtemp(prefix='flux-umask-', dir=os.environ.get('TMPDIR'))
        self.addCleanup(shutil.rmtree, base, True)
        os.chmod(base, 0o755)
        work, job = Path(base) / 'ws', Path(base) / 'job'
        work.mkdir(); job.mkdir()
        fake = Path(base) / 'virtuoso'
        fake.write_text('#!/bin/sh\nmkdir cell_x && mkdir cell_x/layout && echo data > cell_x/layout/layout.oa && echo TFGEN_SUCCESS\n')
        fake.chmod(0o755)
        snapshot = dict(environment={}, virtuoso=str(fake), env_file=None, user=pwd.getpwuid(os.getuid()).pw_name,
                        workspace=str(work), cds_lib=str(work / 'cds.lib'), helper_dirs=[])
        old = os.umask(0o077)           # what the launcher leaves behind
        try:
            cadence.run_skill('', work, job, runtime=snapshot)
        finally:
            os.umask(old)
        mode = lambda p: stat.S_IMODE(os.stat(str(p)).st_mode)
        self.assertEqual(mode(work / 'cell_x'), 0o755)
        self.assertEqual(mode(work / 'cell_x/layout/layout.oa'), 0o644)


class NativeTraversalMinimalPath(unittest.TestCase):
    """xenv 2026-12-15: a caller with a minimal PATH (env -i, cron, desktop launcher: no /usr/sbin) still finds runuser."""

    def test_runuser_outside_path(self):
        try:
            user = pwd.getpwnam(NATIVE_USER)
        except KeyError:
            self.skipTest('native account unavailable')
        with mock.patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}):
            self.assertTrue(cadence._native_can_traverse('/', user))
