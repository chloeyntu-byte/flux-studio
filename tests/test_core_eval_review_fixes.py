"""Regression tests for fixes found while driving Flux from an external tool (hand-off import, runtime discovery, job directories)."""
import json
import os
import pwd
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import cadence
import emx_adapter
import runtime_config as runtime

IS_ROOT = os.geteuid() == 0


def _tmp(prefix):
    temp = tempfile.TemporaryDirectory(prefix=prefix)
    path = Path(temp.name)
    path.chmod(0o755)
    return temp, path


def _make_tool_tree(base, outside=False):
    """An installation with a real wrapper; ``virtuoso`` is a symlink in the tree or in a separate bin folder."""
    install = base / 'cadence' / 'IC'
    real = install / 'tools' / 'dfII' / 'bin' / 'cdnWrapperWithOA'
    real.parent.mkdir(parents=True)
    real.write_text('#!/bin/sh\n')
    real.chmod(0o755)
    (install / 'share' / 'bin').mkdir(parents=True)
    link = (base / 'launchers' / 'virtuoso') if outside else (install / 'tools' / 'dfII' / 'bin' / 'virtuoso')
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)
    return install, link


@unittest.skipUnless(IS_ROOT, 'needs root to create files of other owners')
class P1RootTrustBoundary(unittest.TestCase):
    def setUp(self):
        self.temp, self.ws = _tmp('flux-p1-')
        self.addCleanup(self.temp.cleanup)
        self.mapping = self.ws / 'cds.lib'
        self.mapping.write_text('DEFINE lib lib\n')
        self.mapping.chmod(0o644)
        self.binary = self.ws / 'bin' / 'virtuoso'
        self.binary.parent.mkdir()
        self.binary.write_text('#!/bin/sh\n')
        self.binary.chmod(0o755)

    def discover(self, extra_env=None, workspace=None):
        env = {'PATH': str(self.binary.parent), 'TFGEN_RUN_USER': 'root'}
        env.update(extra_env or {})
        with patch.dict(os.environ, env, clear=True), patch.object(runtime, 'discover_source_process', return_value=None):
            return runtime.discover_runtime(workspace=str(workspace or self.ws))

    def test_world_or_group_writable_top_level_mapping_is_refused_with_details(self):
        for mode in (0o666, 0o664, 0o646):
            self.mapping.chmod(mode)
            with self.assertRaises(ValueError) as caught:
                self.discover()
            text = str(caught.exception)
            self.assertIn(str(self.mapping), text)
            self.assertIn('mode={:04o}'.format(mode), text)
            self.assertIn('uid=0', text)
            self.assertIn('no group/other write', text)

    def test_mapping_owned_by_another_uid_is_refused_naming_only_that_path(self):
        os.chown(str(self.mapping), 1234, 1234)
        with self.assertRaises(ValueError) as caught:
            self.discover()
        text = str(caught.exception)
        self.assertIn(str(self.mapping) + ' is uid=1234', text)
        self.assertNotIn('workspace {} is'.format(self.ws), text)

    def test_every_directory_up_to_slash_is_checked_naming_the_level(self):
        outer = self.ws / 'outer'
        inner = outer / 'inner'
        inner.mkdir(parents=True)
        outer.chmod(0o755)
        inner.chmod(0o755)
        (inner / 'cds.lib').write_text('DEFINE a a\n')
        (inner / 'cds.lib').chmod(0o644)
        self.assertEqual(self.discover(workspace=inner)['warnings'], [])
        outer.chmod(0o775)                                  # group-writable ancestor of the workspace
        with self.assertRaises(ValueError) as caught:
            self.discover(workspace=inner)
        self.assertIn('{} is uid=0 mode=0775'.format(outer), str(caught.exception))
        outer.chmod(0o755)
        os.chown(str(outer), 1234, 1234)                    # ancestor of another owner
        with self.assertRaises(ValueError) as caught:
            self.discover(workspace=inner)
        self.assertIn('{} is uid=1234'.format(outer), str(caught.exception))

    def test_sticky_root_directory_may_be_world_writable_others_may_not(self):
        outer = self.ws / 'outer'
        inner = outer / 'inner'
        inner.mkdir(parents=True)
        inner.chmod(0o755)
        (inner / 'cds.lib').write_text('DEFINE a a\n')
        (inner / 'cds.lib').chmod(0o644)
        outer.chmod(0o1777)                                 # like /tmp
        self.assertEqual(self.discover(workspace=inner)['warnings'], [])
        os.chown(str(outer), 1234, 1234)                    # sticky but not root's: its owner can replace entries
        with self.assertRaisesRegex(ValueError, 'uid=1234'):
            self.discover(workspace=inner)

    def test_trusted_mapping_passes_and_included_writable_files_warn(self):
        self.assertEqual(self.discover()['warnings'], [])
        shared = self.ws / 'shared' / 'cds.lib'
        shared.parent.mkdir()
        shared.write_text('DEFINE x x\n')
        shared.chmod(0o666)
        via_variable = self.ws / 'viavar.lib'
        via_variable.write_text('DEFINE y y\n')
        via_variable.chmod(0o664)
        self.mapping.write_text('DEFINE lib lib\nINCLUDE {}\nSOFTINCLUDE $SHARED_LIBS/viavar.lib\n'
                                'INCLUDE ${{NOT_SET_ANYWHERE}}/cds.lib\n'.format(shared))
        warnings = self.discover({'SHARED_LIBS': str(self.ws)})['warnings']
        text = '\n'.join(warnings)
        self.assertIn(str(shared), text)
        self.assertIn('mode=0666', text)
        self.assertIn(str(via_variable), text)             # the variable form is expanded and checked
        self.assertIn('mode=0664', text)
        self.assertIn('unchecked', text)                   # the one that cannot be expanded is said, not skipped
        self.assertIn('NOT_SET_ANYWHERE', text)

    def _snapshot(self, user='root'):
        return {'user': user, 'virtuoso': str(self.binary), 'workspace': str(self.ws), 'cds_lib': str(self.mapping)}

    def _permitted(self, library, snapshot=None, env=None, last=None):
        technology = {'library_path': str(library), 'library': 'Design', 'technology': 'Tech'}
        with patch.object(runtime, 'LAST_RUNTIME', last), patch.dict(os.environ, env or {}):
            os.environ.pop('TFGEN_DESIGN_ROOT', None) if not env else None
            return runtime.permitted_library(str(library), str(self.ws), technology, {'cds_lib': str(self.mapping)},
                                             runtime=snapshot or self._snapshot())

    def test_root_writes_only_root_owned_unshared_libraries_inside_the_workspace(self):
        good = self.ws / 'Design'
        good.mkdir()
        good.chmod(0o755)
        self.assertEqual(self._permitted(good), good.resolve())
        for mode in (0o775, 0o757):
            good.chmod(mode)
            with self.assertRaises(ValueError) as caught:
                self._permitted(good)
            self.assertIn(str(good), str(caught.exception))
            self.assertIn('mode={:04o}'.format(mode), str(caught.exception))
        good.chmod(0o755)
        os.chown(str(good), 1234, 1234)
        with self.assertRaisesRegex(ValueError, 'uid=1234'):
            self._permitted(good)

    def test_root_checks_the_directories_above_the_library_too(self):
        group = self.ws / 'group'
        group.mkdir()
        group.chmod(0o755)
        library = group / 'Design'
        library.mkdir()
        library.chmod(0o755)
        self.assertEqual(self._permitted(library), library.resolve())
        os.chown(str(group), 1234, 1234)                    # the user can swap `Design` for a symlink
        with self.assertRaises(ValueError) as caught:
            self._permitted(library)
        self.assertIn('{} is uid=1234'.format(group), str(caught.exception))

    def test_root_refuses_a_library_outside_workspace_and_design_root(self):
        other, other_path = _tmp('flux-p1-out-')
        self.addCleanup(other.cleanup)
        lib = other_path / 'Design'
        lib.mkdir()
        lib.chmod(0o755)
        with self.assertRaisesRegex(ValueError, 'outside the workspace'):
            self._permitted(lib)
        self.assertEqual(self._permitted(lib, snapshot=dict(self._snapshot(), design_root=str(other_path))), lib.resolve())

    def test_authorization_follows_the_snapshot_not_the_last_discovery(self):
        lib = self.ws / 'Design'
        lib.mkdir()
        lib.chmod(0o775)                                   # fine for a non-root run, refused for root
        root_snapshot, user_snapshot = self._snapshot('root'), self._snapshot('nobody')
        # the global says root, the job's own snapshot says nobody: allowed
        self.assertEqual(self._permitted(lib, snapshot=user_snapshot, last=root_snapshot), lib.resolve())
        # the global says nobody, the job's snapshot says root: refused
        with self.assertRaisesRegex(ValueError, 'mode=0775'):
            self._permitted(lib, snapshot=root_snapshot, last=user_snapshot)

    def test_installation_protection_follows_the_snapshot_not_the_last_discovery(self):
        install, link = _make_tool_tree(self.ws)
        library = install / 'share' / 'cdssetup'
        library.mkdir()
        harmless = self._snapshot('nobody')
        mine = dict(self._snapshot('nobody'), virtuoso=str(link))
        with self.assertRaisesRegex(ValueError, 'installation libraries are protected'):
            self._permitted(library, snapshot=mine, last=harmless)

    def test_a_snapshot_is_required(self):
        with self.assertRaisesRegex(ValueError, 'runtime snapshot'):
            runtime.permitted_library(str(self.ws), str(self.ws), {'library_path': str(self.ws)})

    def test_non_root_native_user_is_not_subject_to_the_root_rules(self):
        lib = self.ws / 'Design'
        lib.mkdir()
        lib.chmod(0o775)
        self.assertEqual(self._permitted(lib, snapshot=self._snapshot('nobody')), lib.resolve())

    def test_gui_runtime_status_shows_the_warnings(self):
        import app

        class Var:
            value = ''

            def set(self, value):
                self.value = value
        stub = SimpleNamespace(runtime_info=Var())
        app.TransformerApp._show_runtime(stub, dict(source='launch PATH', virtuoso='/x/virtuoso', user='root',
                                                    warnings=['Included library mapping /a/b is uid=0 mode=0666: x',
                                                              'Included library mapping unchecked (variable not set): y']))
        self.assertIn('2 warning', stub.runtime_info.value)
        self.assertIn('/a/b', stub.runtime_info.value)
        app.TransformerApp._show_runtime(stub, dict(source='launch PATH', virtuoso='/x/virtuoso', user='root', warnings=[]))
        self.assertNotIn('warning', stub.runtime_info.value)


class P1InstallRootFromRealLocation(unittest.TestCase):
    def setUp(self):
        self.temp, self.base = _tmp('flux-p1b-')
        self.addCleanup(self.temp.cleanup)
        self.install, self.link = _make_tool_tree(self.base, outside=True)

    def test_install_root_found_for_a_launcher_outside_the_tree(self):
        self.assertEqual(runtime.install_root(str(self.link)), self.install.resolve())
        self.assertEqual(runtime.install_root(str(self.base / 'nothing')), None)

    def test_installation_libraries_are_protected_for_an_outside_launcher(self):
        library = self.install / 'share' / 'cdssetup'
        library.mkdir()
        workspace = self.base / 'ws'
        workspace.mkdir()
        (workspace / 'cds.lib').write_text('x\n')
        snapshot = {'user': 'nobody', 'virtuoso': str(self.link), 'workspace': str(workspace)}
        with self.assertRaisesRegex(ValueError, 'installation libraries are protected'):
            runtime.permitted_library(str(library), str(workspace),
                                      {'library_path': str(library), 'library': 'A', 'technology': 'B'}, runtime=snapshot)

    def test_emx_discovery_uses_the_installation_of_an_outside_launcher(self):
        product = self.install.parent / 'EMX_6'
        cfg = product / 'virtuoso_ui' / 'emxinterface' / 'emxskill' / 'emxconfig.il'
        cfg.parent.mkdir(parents=True)
        cfg.write_text('EMX_program = "emx"\n')
        self.assertEqual(emx_adapter._related_emx_configs(str(self.link)), [cfg.resolve()])

    def test_local_layout_real_wrapper_in_share_bin_symlink_in_tools(self):
        """IC618 here: tools/dfII/bin/virtuoso -> share/bin/cdnWrapperWithOA (no `tools` above the real file)."""
        temp, base = _tmp('flux-p1d-')
        self.addCleanup(temp.cleanup)
        install = base / 'IC618'
        real = install / 'share' / 'bin' / 'cdnWrapperWithOA'
        real.parent.mkdir(parents=True)
        real.write_text('#!/bin/sh\n')
        link = install / 'tools' / 'dfII' / 'bin' / 'virtuoso'
        link.parent.mkdir(parents=True)
        link.symlink_to(real)
        self.assertEqual(runtime.install_root(str(link)), install)
        self.assertIn(str(link.parent), runtime.helper_directories(str(link)))
        cfg = base / 'EMX_6' / 'emxinterface' / 'emxskill' / 'emxconfig.il'
        cfg.parent.mkdir(parents=True)
        cfg.write_text('EMX_program = "emx"\n')
        self.assertEqual(emx_adapter._related_emx_configs(str(link)), [cfg.resolve()])

    def test_launcher_in_a_directory_symlink_to_dfii_bin(self):
        """/x/dirlink -> IC/tools/dfII/bin and the launcher is /x/dirlink/virtuoso."""
        temp, base = _tmp('flux-p1f-')
        self.addCleanup(temp.cleanup)
        install = base / 'IC618'
        real = install / 'share' / 'bin' / 'cdnWrapperWithOA'
        real.parent.mkdir(parents=True)
        real.write_text('#!/bin/sh\n')
        real.chmod(0o755)
        bin_dir = install / 'tools' / 'dfII' / 'bin'
        bin_dir.mkdir(parents=True)
        (bin_dir / 'virtuoso').symlink_to(real)
        outside = base / 'launchers'
        outside.mkdir()
        (outside / 'dirlink').symlink_to(bin_dir, target_is_directory=True)
        launcher = str(outside / 'dirlink' / 'virtuoso')
        self.assertEqual([root for root, _ in runtime.install_roots(launcher)], [install])
        library = install / 'share' / 'cdssetup'
        library.mkdir()
        workspace = base / 'ws'
        workspace.mkdir()
        (workspace / 'cds.lib').write_text('x\n')
        with self.assertRaisesRegex(ValueError, 'installation libraries are protected'):
            runtime.permitted_library(str(library), str(workspace), {'library_path': str(library), 'library': 'A',
                                      'technology': 'B'}, runtime={'user': 'nobody', 'virtuoso': launcher})
        cfg = base / 'EMX_6' / 'emxinterface' / 'emxskill' / 'emxconfig.il'
        cfg.parent.mkdir(parents=True)
        cfg.write_text('EMX_program = "emx"\n')
        self.assertEqual(emx_adapter._related_emx_configs(launcher), [cfg.resolve()])

    def test_union_of_every_tools_ancestor(self):
        temp, base = _tmp('flux-p1g-')
        self.addCleanup(temp.cleanup)
        inner = base / 'tools' / 'vendor' / 'tools.lnx86' / 'dfII' / 'bin'
        inner.mkdir(parents=True)
        tool = inner / 'virtuoso'
        tool.write_text('#!/bin/sh\n')
        roots = [root for root, _ in runtime.install_roots(str(tool))]
        self.assertEqual(sorted(map(str, roots)), sorted([str(base), str(base / 'tools' / 'vendor')]))

    def test_launcher_symlinked_to_the_installations_own_symlink(self):
        """/x/bin/virtuoso -> IC/tools/dfII/bin/virtuoso -> IC/share/bin/cdnWrapperWithOA: only the middle link is in a tools tree."""
        temp, base = _tmp('flux-p1e-')
        self.addCleanup(temp.cleanup)
        install = base / 'IC618'
        real = install / 'share' / 'bin' / 'cdnWrapperWithOA'
        real.parent.mkdir(parents=True)
        real.write_text('#!/bin/sh\n')
        middle = install / 'tools' / 'dfII' / 'bin' / 'virtuoso'
        middle.parent.mkdir(parents=True)
        middle.symlink_to(real)
        outer = base / 'launchers' / 'virtuoso'
        outer.parent.mkdir()
        outer.symlink_to(middle)
        self.assertEqual(runtime.install_root(str(outer)), install)
        cfg = base / 'EMX_6' / 'emxinterface' / 'emxskill' / 'emxconfig.il'
        cfg.parent.mkdir(parents=True)
        cfg.write_text('EMX_program = "emx"\n')
        self.assertEqual(emx_adapter._related_emx_configs(str(outer)), [cfg.resolve()])

    def test_strmout_is_found_in_the_real_installation_not_a_path_fallback(self):
        strm = self.install / 'tools' / 'dfII' / 'bin' / 'strmout'
        strm.write_text('#!/bin/sh\n')
        strm.chmod(0o755)
        snapshot = {'virtuoso': str(self.link), 'workspace': str(self.base),
                    'helper_dirs': runtime.helper_directories(str(self.link))}
        self.assertIn(str(strm.parent), snapshot['helper_dirs'])
        # the same search discover_config runs
        found = [os.path.join(f, 'strmout') for f in [os.path.dirname(runtime.keep_path(self.link))] + snapshot['helper_dirs']
                 if os.path.isfile(os.path.join(f, 'strmout'))]
        self.assertEqual(found[0], str(strm))

    def test_keep_path_never_collapses_dotdot_and_the_checked_object_is_the_one_returned(self):
        self.assertEqual(runtime.keep_path('/a/b/../c'), '/a/b/../c')
        cwd = os.getcwd()
        self.assertEqual(runtime.keep_path('rel/x'), os.path.join(cwd, 'rel/x'))
        # a symlinked directory: `dir/../virtuoso` differs from the target's parent's virtuoso
        other = self.base / 'elsewhere'
        other.mkdir()
        (other / 'virtuoso').write_text('#!/bin/sh\n')
        (other / 'virtuoso').chmod(0o755)
        sub = self.base / 'real' / 'sub'
        sub.mkdir(parents=True)
        (self.base / 'real' / 'virtuoso').write_text('#!/bin/sh\n')
        (self.base / 'real' / 'virtuoso').chmod(0o755)
        (other / 'sub').symlink_to(sub)
        value = str(other / 'sub' / '..' / 'virtuoso')
        returned = runtime._executable(value, None)
        self.assertEqual(returned, value)                      # the same object the OS resolved when it checked it
        self.assertEqual(os.path.realpath(returned), str((self.base / 'real' / 'virtuoso').resolve()))


def _info(path):
    st = Path(path).stat()
    return st.st_uid, stat.S_IMODE(st.st_mode)


@unittest.skipUnless(IS_ROOT, 'needs root to hand directories to another account')
class P1JobDirectoriesRootForAnotherAccount(unittest.TestCase):
    """root runs the tools as another account: nothing of the run lives where that account can rewrite it."""

    def setUp(self):
        try:
            self.account = pwd.getpwnam('nobody')
        except KeyError:
            self.skipTest('nobody unavailable')
        self.temp, self.base = _tmp('flux-p1c-')
        self.addCleanup(self.temp.cleanup)
        self.ws = self.base / 'ws'
        self.ws.mkdir()
        self.ws.chmod(0o777)                                # the account owns / rewrites its workspace
        self.install = self.base / 'install'
        self.install.mkdir()
        self.install.chmod(0o755)
        self.home = self.base / 'roothome'
        self.home.mkdir()
        self.home.chmod(0o755)
        self.snapshot = {'workspace': str(self.ws), 'user': 'nobody'}
        for patcher in (patch.object(cadence, 'ROOT', self.install), patch.object(cadence, 'STATE_ROOT', self.home)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_installation_runtime_root_owned_job_directory_handed_to_the_account(self):
        job = cadence.job_dir('generate', self.snapshot)
        self.assertEqual(job.parent, self.install.resolve() / 'runtime')
        self.assertEqual(_info(job.parent), (0, 0o755))                   # level stays root's
        self.assertEqual(_info(job), (self.account.pw_uid, 0o700))        # only the job is the account's
        self.assertEqual(list(self.ws.iterdir()), [])                     # nothing written into the workspace
        again = cadence.job_dir('generate', self.snapshot)                # existing level
        self.assertNotEqual(job, again)

    def test_installation_runtime_symlink_is_refused_and_a_runtime_not_roots_alone_is_not_used(self):
        target = self.base / 'elsewhere'
        target.mkdir(mode=0o755)
        (self.install / 'runtime').symlink_to(target, target_is_directory=True)
        job = cadence.job_dir('generate', self.snapshot)         # the planted link is skipped, the next candidate used
        location = json.loads((job / 'job-location.json').read_text())
        self.assertEqual(location['used'], 'state directory')
        self.assertEqual([item['candidate'] for item in location['skipped']], ['installation runtime'])
        self.assertIn('not a symlink', location['skipped'][0]['reason'])
        self.assertEqual(list(target.iterdir()), [])
        (self.install / 'runtime').unlink()
        runtime_dir = self.install / 'runtime'
        runtime_dir.mkdir(mode=0o755)
        for owner, mode in ((0, 0o775), (1234, 0o755)):
            # an installation `runtime` that is not root's alone is never used: the job goes to root's cache instead
            os.chown(str(runtime_dir), owner, owner)
            runtime_dir.chmod(mode)
            job = cadence.job_dir('generate', self.snapshot)
            self.assertEqual(job.parent.parent.parent.parent, self.home.resolve())
            self.assertEqual(_info(runtime_dir), (owner, mode))
            self.assertEqual(list(runtime_dir.iterdir()), [])

    def test_writable_installation_falls_back_to_root_cache_keyed_by_the_workspace(self):
        import hashlib
        self.install.chmod(0o775)                                          # not root's alone: not a place for root's jobs
        job = cadence.job_dir('generate', self.snapshot)
        digest = hashlib.sha256(str(self.ws.resolve()).encode()).hexdigest()[:16]
        self.assertEqual(job.parent, self.home.resolve() / 'flux' / 'jobs' / digest)
        for level in (job.parent, job.parent.parent, job.parent.parent.parent):
            self.assertEqual(_info(level), (0, 0o755), level)
        self.assertEqual(_info(job), (self.account.pw_uid, 0o700))
        self.assertFalse((self.install / 'runtime').exists())
        # a symlink planted in the cache chain is refused
        target = self.base / 'elsewhere'
        target.mkdir(mode=0o755)
        digest_dir = job.parent
        for entry in digest_dir.iterdir():
            pass
        os.rename(str(job.parent.parent), str(self.base / 'old-jobs'))
        job.parent.parent.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'not a symlink'):
            cadence.job_dir('generate', self.snapshot)
        self.assertEqual(list(target.iterdir()), [])

    def test_two_first_jobs_at_once_both_succeed(self):
        started, release = threading.Event(), threading.Event()
        real = os.fchown
        calls = []

        def slow(fd, uid, gid):
            if not calls:
                calls.append(1)
                started.set()
                release.wait(5)
            return real(fd, uid, gid)
        results, errors = [], []

        def run():
            try:
                results.append(cadence.job_dir('generate', self.snapshot))
            except Exception as exc:                 # noqa: BLE001
                errors.append(exc)
        with patch.object(cadence.os, 'fchown', side_effect=slow):
            first = threading.Thread(target=run)
            first.start()
            self.assertTrue(started.wait(5))
            second = threading.Thread(target=run)
            second.start()
            threading.Event().wait(0.3)
            release.set()
            first.join(10)
            second.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(len(set(results)), 2)


@unittest.skipUnless(IS_ROOT, 'needs root')
class P1JobDirectoriesSameAccount(unittest.TestCase):
    """The design user running Flux itself (here root as root): <workspace>/flux_runtime/jobs, opened by descriptor."""

    def setUp(self):
        self.temp, self.ws = _tmp('flux-p1c2-')
        self.addCleanup(self.temp.cleanup)
        self.snapshot = {'workspace': str(self.ws), 'user': 'root'}
        self.outer = self.ws / ('flux_runtime')

    def test_levels_are_the_accounts_and_second_use_reuses_them(self):
        first = cadence.job_dir('generate', self.snapshot)
        self.assertEqual(first.parent, self.outer.resolve() / 'jobs')
        self.assertEqual(_info(self.outer), (0, 0o755))
        self.assertEqual(_info(self.outer / 'jobs'), (0, 0o700))
        self.assertNotEqual(first, cadence.job_dir('generate', self.snapshot))

    def test_symlinked_levels_are_refused_and_targets_untouched(self):
        target = self.ws / 'elsewhere'
        target.mkdir(mode=0o755)
        self.outer.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'not a symlink'):
            cadence.job_dir('generate', self.snapshot)
        self.outer.unlink()
        cadence.job_dir('generate', self.snapshot)
        os.rename(str(self.outer / 'jobs'), str(self.ws / 'old-jobs'))
        (self.outer / 'jobs').symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'not a symlink'):
            cadence.job_dir('generate', self.snapshot)
        self.assertEqual(list(target.iterdir()), [])

    def test_an_existing_level_of_another_owner_is_refused_even_if_enterable(self):
        self.outer.mkdir(mode=0o755)
        os.chown(str(self.outer), 1234, 1234)
        with self.assertRaisesRegex(ValueError, 'cannot use existing directory'):
            cadence.job_dir('generate', self.snapshot)
        self.assertEqual(_info(self.outer), (1234, 0o755))


class P3ReceiptWorkspaceFromJobJson(unittest.TestCase):
    def test_workspace_only_in_job_json_finds_the_new_location(self):
        import video_layout
        temp, scratch = _tmp('flux-p3e-')
        self.addCleanup(temp.cleanup)
        install, workspace = scratch / 'flux', scratch / 'workspace'
        name, sha = '20261216-120000_generate_abcdef', 'a' * 64
        folder = workspace / ('flux_runtime') / 'jobs' / name
        source = dict(library='Design', cell='Cur', technology='generic_a', workspace=str(workspace))
        folder.mkdir(parents=True)
        (folder / 'result.json').write_text(json.dumps(dict(source, ok=True, view='layout', geometry_hash=sha)))
        (folder / 'geometry.json').write_text('{}')
        job = scratch / 'job'
        job.mkdir()
        (job / 'job.json').write_text(json.dumps(dict(source=source, geometry_sha256=sha)))
        row = dict(id='Cur', source=dict(library='Design', cell='Cur', technology='generic_a'), job_dir=str(job))
        with patch.object(video_layout, 'ROOT', install):
            self.assertEqual(sorted(video_layout.index_legacy_receipts([row])), ['Cur'])


class P3EmHintPerHandoff(unittest.TestCase):
    def test_a_b_a_keeps_the_edit_made_on_a(self):
        import emx_page

        class Var:
            def __init__(self, value=''):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value
        page = SimpleNamespace(v={'freq_mode': Var('linear'), 'freq_values': Var()}, discovery_text=Var())

        def source(identifier):
            return {'ds_handoff': {'id': identifier, 'em_hint': {'f_min_hz': 1e8, 'f0_hz': 4e9, 'f_max_hz': 12e9}}}
        emx_page.EMXPage._apply_em_hint(page, source('A'))
        recommended = page.v['freq_values'].get()
        page.v['freq_values'].set('5e9')                             # the user edits A
        emx_page.EMXPage._apply_em_hint(page, source('B'))
        self.assertEqual(page.v['freq_values'].get(), recommended)   # B gets its own recommendation
        page.v['freq_values'].set('6e9')
        emx_page.EMXPage._apply_em_hint(page, source('A'))
        self.assertEqual(page.v['freq_values'].get(), '5e9')
        emx_page.EMXPage._apply_em_hint(page, source('B'))
        self.assertEqual(page.v['freq_values'].get(), '6e9')


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires private Tk display')
class P2ColdStartHandoffWithoutLibrary(unittest.TestCase):
    """The real start-up: the library context never arrives, only the fallback model is installed, a hand-off of
    another model is opened, then a library is loaded by hand."""

    def test_parameters_shown_then_applied_after_the_manual_library_load(self):
        import time
        import tkinter as tk
        import app
        import backend
        temp, base = _tmp('flux-p4-')
        self.addCleanup(temp.cleanup)
        handoff = base / 'h.json'
        handoff.write_text(json.dumps(dict(schema='ds.flux_handoff.v1', ds_handoff={'id': 'startup'},
                                           design=dict(model='differential_inductor',
                                                       parameters={'width': 7.5, 'turns': 3}))))
        tech = json.loads((HERE / 'fixtures' / 'generic_a.json').read_text())
        root = tk.Tk()
        root.withdraw()
        with patch.object(backend, 'load_context', side_effect=ValueError('No mapped library in the test workspace')):
            ui = app.TransformerApp(root)
            root.after(0, ui.load_design_file, str(handoff))
            for _ in range(80):
                root.update()
                time.sleep(0.01)
            self.assertTrue(ui.pending_design)
            self.assertEqual(float(ui.vars['width'].get()), 7.5)
            self.assertEqual(sorted(ui.waiting_design_shown), ['turns', 'width'])
            self.assertEqual(ui.current_model, 'differential_inductor')
            entry = dict(name='ReviewDesign', available=True, technology=tech['technology'], workspace=str(base),
                         layers=tech['layers'],
                         model_default_layers={m['id']: backend.layer_defaults(tech, m['id']) for m in backend.models()})
            said = []           # every status line: the live preview that follows writes its own
            ui.status.trace_add('write', lambda *_: said.append(ui.status.get()))
            ui._result(0, 'library', ui.revision, True, entry)
            for _ in range(20):
                root.update()
                time.sleep(0.01)
            self.assertFalse(ui.pending_design, ui.status.get())
            self.assertEqual(ui.current_model, 'differential_inductor')
            self.assertEqual(int(ui.vars['turns'].get()), 3)
            self.assertIn('Design loaded', ' '.join(said))
            ui.destroy()

    def test_a_failed_application_keeps_the_pending_design(self):
        import tkinter as tk
        import app
        import backend
        temp, base = _tmp('flux-p4b-')
        self.addCleanup(temp.cleanup)
        handoff = base / 'h.json'
        handoff.write_text(json.dumps(dict(schema='ds.flux_handoff.v1', design=dict(model='differential_inductor', parameters={}))))
        tech = json.loads((HERE / 'fixtures' / 'generic_a.json').read_text())
        root = tk.Tk()
        root.withdraw()
        with patch.object(backend, 'load_context', side_effect=ValueError('none')):
            ui = app.TransformerApp(root)
            ui.pending_design = str(handoff)
            entry = dict(name='D', available=True, technology=tech['technology'], workspace=str(base), layers=tech['layers'],
                         model_default_layers={m['id']: backend.layer_defaults(tech, m['id']) for m in backend.models()})
            with patch.object(ui, 'apply_design', side_effect=ValueError('boom')):
                ui._result(0, 'library', ui.revision, True, entry)
            self.assertEqual(ui.pending_design, str(handoff))
            ui.destroy()


class P3EmHintLinearFields(unittest.TestCase):
    def test_linear_start_stop_count_come_back_with_the_handoff(self):
        import emx_page

        class Var:
            def __init__(self, value=''):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value
        fields = dict(freq_mode='linear', freq_values='', freq_start='1e9', freq_stop='3e9', freq_amount='3')
        page = SimpleNamespace(v={k: Var(v) for k, v in fields.items()}, discovery_text=Var())

        def source(identifier, **extra):
            return {'ds_handoff': dict({'id': identifier, 'em_hint': {'f_min_hz': 1e8, 'f0_hz': 4e9, 'f_max_hz': 12e9}}, **extra)}
        emx_page.EMXPage._apply_em_hint(page, source('A'))
        page.v['freq_mode'].set('linear')                              # the user goes back to a linear sweep on A
        page.v['freq_start'].set('2e9')
        page.v['freq_stop'].set('9e9')
        page.v['freq_amount'].set('8')
        emx_page.EMXPage._apply_em_hint(page, source('B'))
        page.v['freq_start'].set('4e9')
        page.v['freq_stop'].set('8e9')
        page.v['freq_amount'].set('5')
        emx_page.EMXPage._apply_em_hint(page, source('A'))
        self.assertEqual([page.v[k].get() for k in ('freq_mode', 'freq_start', 'freq_stop', 'freq_amount')],
                         ['linear', '2e9', '9e9', '8'])
        emx_page.EMXPage._apply_em_hint(page, source('B'))
        self.assertEqual([page.v[k].get() for k in ('freq_start', 'freq_stop', 'freq_amount')], ['4e9', '8e9', '5'])

    def test_a_changed_hint_with_the_same_id_does_not_refill(self):
        import emx_page

        class Var:
            def __init__(self, value=''):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value
        page = SimpleNamespace(v={k: Var() for k in ('freq_mode', 'freq_values', 'freq_start', 'freq_stop', 'freq_amount')},
                               discovery_text=Var())
        emx_page.EMXPage._apply_em_hint(page, {'ds_handoff': {'id': 'A', 'em_hint': {'f0_hz': 4e9, 'f_max_hz': 12e9}}})
        page.v['freq_values'].set('5e9')
        emx_page.EMXPage._apply_em_hint(page, {'ds_handoff': {'id': 'A', 'em_hint': {'f0_hz': 6e9, 'f_max_hz': 20e9}}})
        self.assertEqual(page.v['freq_values'].get(), '5e9')


import jobfiles
from core_only import setUpModule  # noqa: F401,E402


class R1PrivilegedWritesInsideAJobDirectory(unittest.TestCase):
    """root never writes through a name the account could have planted."""

    def setUp(self):
        self.temp, self.dir = _tmp('flux-r1-')
        self.addCleanup(self.temp.cleanup)
        self.victim = self.dir / 'victim'
        self.victim.write_text('unchanged')

    def test_a_planted_symlink_is_refused_for_every_kind_of_write_and_the_target_is_untouched(self):
        (self.dir / 'new.json').symlink_to(self.victim)
        with self.assertRaises(FileExistsError):
            jobfiles.write_new(self.dir, 'new.json', 'x')
        with self.assertRaises(jobfiles.JobFileError):
            jobfiles.create(self.dir, 'new.json')
        (self.dir / 'again.json').symlink_to(self.victim)
        with self.assertRaises(jobfiles.JobFileError):
            jobfiles.rewrite(self.dir, 'again.json', 'x')
        with self.assertRaises(jobfiles.JobFileError):
            jobfiles.rewrite(self.dir, 'again.json', 'x', append=True)
        with self.assertRaises(jobfiles.JobFileError):
            jobfiles.read(self.dir, 'again.json')
        (self.dir / 'job.json.tmp').symlink_to(self.victim)           # the temporary name of a replace
        with self.assertRaises(jobfiles.JobFileError):
            jobfiles.replace(self.dir, 'job.json', 'x')
        self.assertEqual(self.victim.read_text(), 'unchanged')

    def test_the_job_directory_itself_may_not_be_a_link(self):
        link = self.dir / 'jobs-link'
        link.symlink_to(self.dir, target_is_directory=True)
        with self.assertRaises(jobfiles.JobFileError):
            jobfiles.write_new(link, 'x.json', 'x')
        self.assertFalse((self.dir / 'x.json').exists())

    @unittest.skipUnless(IS_ROOT, 'needs root to create files of other owners')
    def test_a_file_of_another_owner_or_with_other_links_is_not_rewritten(self):
        theirs = self.dir / 'theirs.json'
        theirs.write_text('mine')
        os.chown(str(theirs), 1234, 1234)
        with self.assertRaisesRegex(jobfiles.JobFileError, 'belongs to uid 1234'):
            jobfiles.rewrite(self.dir, 'theirs.json', 'x')
        self.assertEqual(theirs.read_text(), 'mine')
        shared = self.dir / 'shared.json'
        shared.write_text('same inode')
        os.link(str(shared), str(self.dir / 'other-name.json'))
        with self.assertRaisesRegex(jobfiles.JobFileError, 'hard links'):
            jobfiles.rewrite(self.dir, 'shared.json', 'x')
        self.assertEqual(shared.read_text(), 'same inode')
        # an expected owner can be named (the directory's, or a uid)
        jobfiles.rewrite(self.dir, 'theirs.json', 'ok', owner=1234)
        self.assertEqual(theirs.read_text(), 'ok')

    def test_new_files_are_exclusive_regular_and_have_the_requested_mode(self):
        jobfiles.write_new(self.dir, 'a.json', '{}', 0o644)
        self.assertEqual(stat.S_IMODE((self.dir / 'a.json').stat().st_mode), 0o644)
        with self.assertRaises(FileExistsError):
            jobfiles.write_new(self.dir, 'a.json', '{}')                # an existing file is never overwritten
        jobfiles.replace(self.dir, 'a.json', '{"v": 2}')
        self.assertEqual(jobfiles.read_text(self.dir, 'a.json'), '{"v": 2}')
        self.assertFalse((self.dir / 'a.json.tmp').exists())

    def _snapshot(self, workspace, virtuoso):
        return {'workspace': str(workspace), 'cds_lib': str(workspace / 'cds.lib'), 'virtuoso': str(virtuoso),
                'user': 'root', 'environment': {}, 'env_file': None, 'helper_dirs': []}

    def test_run_skill_writes_its_files_exclusively_and_logs_through_one_descriptor(self):
        workspace = self.dir / 'ws'
        workspace.mkdir()
        (workspace / 'cds.lib').write_text('x\n')
        tool = self.dir / 'virtuoso'
        tool.write_text('#!/bin/sh\necho "TFGEN_PDK_SUCCESS"\necho "from stderr" >&2\n')
        tool.chmod(0o755)
        job = self.dir / 'job'
        job.mkdir()
        snapshot = self._snapshot(workspace, tool)
        output = cadence.run_skill('ignored\n', str(workspace), job, runtime=snapshot)
        self.assertIn('TFGEN_PDK_SUCCESS', output)
        self.assertIn('from stderr', output)
        self.assertEqual((job / 'stdout.log').read_text(), output)         # the file the child wrote to is the log
        self.assertEqual((job / 'job.il').read_text(), 'ignored\n')

    def test_run_skill_refuses_a_planted_job_script_or_log_before_starting_anything(self):
        workspace = self.dir / 'ws'
        workspace.mkdir()
        (workspace / 'cds.lib').write_text('x\n')
        marker = self.dir / 'started'
        tool = self.dir / 'virtuoso'
        tool.write_text('#!/bin/sh\ntouch %s\n' % marker)
        tool.chmod(0o755)
        snapshot = self._snapshot(workspace, tool)
        for planted in ('job.il', 'stdout.log'):
            job = self.dir / ('job-' + planted)
            job.mkdir()
            (job / planted).symlink_to(self.victim)
            with self.assertRaises(jobfiles.JobFileError):
                cadence.run_skill('x\n', str(workspace), job, runtime=snapshot)
            self.assertEqual(self.victim.read_text(), 'unchanged')
        self.assertFalse(marker.exists())                                   # the tool never ran

    def test_write_cell_refuses_planted_result_files_and_leaves_their_targets(self):
        geometry = {'ports': [], 'polygons': [], 'vias': []}
        technology = {'library_path': str(self.dir), 'technology': 'T', 'technology_path': '/x', 'library': 'L'}
        for planted in ('design.json', 'geometry.json'):
            job = self.dir / ('wc-' + planted)
            job.mkdir()
            (job / planted).symlink_to(self.victim)
            with patch.object(cadence, 'job_dir', return_value=job), \
                    patch.object(runtime, 'permitted_library', return_value=self.dir):
                with self.assertRaises(jobfiles.JobFileError):
                    cadence.write_cell('Lib', 'Cell', str(self.dir), technology, {'geometry': geometry}, {},
                                       runtime={'user': 'root', 'workspace': str(self.dir)})
            self.assertEqual(self.victim.read_text(), 'unchanged')

    # path-based I/O that is deliberately left, with the reason (file, text on the line)
    ALLOWED_PATH_IO = (
        ('technology.py', "tech = json.loads(path.read_text(encoding='utf-8'))", 'a user-supplied offline technology file, not a job file'),
        ('emx_adapter.py', "with Path(path).open('rb') as handle:", 'sha256 of an input the user named (a process or layer-map file; links allowed)'),
        ('emx_adapter.py', "text = Path(path).read_text(encoding='utf-8')", 'the EMX configuration file, not a job file'),
        ('emx_adapter.py', "inputs['layer_map']['path']).read_text", 'the layer-map input, not a job file'),
        ('emx_adapter.py', "Path(entry.path, 'stat').read_text", '/proc'),
        ('emx_adapter.py', "Path(entry.path, 'io').read_text", '/proc'),
        ('emx_adapter.py', "Path('/proc/meminfo').read_text", '/proc'),
        ('emx_adapter.py', "Path('/proc/stat').read_text", '/proc'),
        ('emx_adapter.py', "read_bytes=0, write_bytes=0", 'a statistics key, not a call'),
        ('emx_adapter.py', "sample['read_bytes']", 'a statistics key, not a call'),
        ('emx_adapter.py', "'read_bytes', 'write_bytes'", 'a statistics key, not a call'),
        ('passive_top.py', "sys.stdout", 'not file I/O'),
    )

    def test_no_privileged_read_or_write_by_path_is_left_in_job_directories(self):
        import re
        root = HERE.parent
        pattern = re.compile(r"\.write_text\(|\.write_bytes\(|\.read_text\(|\.read_bytes\(|(?<![\w.])open\(|\.open\(|json\.load\(open")
        offenders = []
        for name in ('cadence.py', 'technology.py', 'passive_top.py', 'emx_adapter.py'):  # backend.py: user preset files only
            for number, line in enumerate((root / name).read_text().splitlines(), 1):
                text = line.strip()
                if text.startswith('#') or not pattern.search(line) or 'jobfiles.' in line or 'os.open(' in line:
                    continue
                if any(name == allowed and snippet in line for allowed, snippet, _ in self.ALLOWED_PATH_IO):
                    continue
                offenders.append('%s:%d %s' % (name, number, text))
        self.assertEqual(offenders, [])

    def test_reading_job_outputs_refuses_a_planted_symlink(self):
        import emx_adapter
        import passive_top
        real = self.dir / 'real.s2p'
        real.write_text('! x\n# Hz S RI R 50\n1e9 0 0 0 0 0 0 0 0\n')
        link = self.dir / 'job.s2p'
        link.symlink_to(real)
        for call in (lambda: emx_adapter.read_touchstone(str(link), 2),
                     lambda: emx_adapter._hash_job(str(link)),
                     lambda: emx_adapter.check_gds(str(link), [], 'x') if hasattr(emx_adapter, 'check_gds') else (_ for _ in ()).throw(jobfiles.JobFileError('n/a')),
                     lambda: passive_top.gds_canonical_sha256(str(link)),
                     lambda: passive_top.job_fingerprint({'assembly': {'passive_geometry_file': str(link)}}, {})):
            with self.assertRaises(jobfiles.JobFileError):
                call()
        # a regular file reads and hashes as before
        self.assertEqual(emx_adapter._hash_job(str(real)), emx_adapter._hash(str(real)))
        self.assertEqual(len(emx_adapter.read_touchstone(str(real), 2)['rows']), 1)

    def test_em_cell_skill_compares_the_resolved_library_path_in_root_mode(self):
        real = self.dir / 'lib-real'
        real.mkdir()
        link = self.dir / 'lib-link'
        link.symlink_to(real, target_is_directory=True)
        technology = {'library_path': str(link)}
        self.assertEqual(cadence.expected_library_string(real.resolve(), technology, {'user': 'root'}), str(real.resolve()))
        self.assertEqual(cadence.expected_library_string(real.resolve(), technology, {'user': 'nobody'}), str(link))
        source = (HERE.parent / 'passive_top.py').read_text()
        line = next(l for l in source.splitlines() if 'PTOP library binding changed' in l)
        self.assertIn('expected_library_string(library_path, tech, runtime)', line)
        self.assertNotIn("tech['library_path']", line)


@unittest.skipUnless(IS_ROOT, 'needs root')
class R2CandidatesAreCheckedFromSlashAndFallThrough(unittest.TestCase):
    def setUp(self):
        try:
            self.account = pwd.getpwnam('nobody')
        except KeyError:
            self.skipTest('nobody unavailable')
        self.temp, self.base = _tmp('flux-r2-')
        self.addCleanup(self.temp.cleanup)
        self.ws = self.base / 'ws'
        self.ws.mkdir()
        self.ws.chmod(0o777)
        self.state = self.base / 'state'
        self.state.mkdir(mode=0o755)
        self.snapshot = {'workspace': str(self.ws), 'user': 'nobody'}
        self.install = self.base / 'outer' / 'install'
        self.install.mkdir(parents=True)
        for path in (self.base / 'outer', self.install):
            path.chmod(0o755)
        for patcher in (patch.object(cadence, 'ROOT', self.install), patch.object(cadence, 'STATE_ROOT', self.state)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def location(self, job):
        return json.loads((job / 'job-location.json').read_text())

    def test_installation_runtime_wins_when_everything_above_it_is_roots(self):
        job = cadence.job_dir('generate', self.snapshot)
        self.assertEqual(self.location(job)['used'], 'installation runtime')
        self.assertEqual(self.location(job)['skipped'], [])

    def test_an_installation_below_a_directory_the_account_can_write_is_skipped_naming_the_level(self):
        (self.base / 'outer').chmod(0o775)                    # an ancestor of the installation, not of the state dir
        job = cadence.job_dir('generate', self.snapshot)
        location = self.location(job)
        self.assertEqual(location['used'], 'state directory')
        self.assertIn('{} is uid=0 mode=0775'.format(self.base / 'outer'), location['skipped'][0]['reason'])
        self.assertFalse((self.install / 'runtime').exists())  # nothing was created in the unsafe place

    def test_an_installation_owned_by_the_account_is_skipped(self):
        os.chown(str(self.install), self.account.pw_uid, self.account.pw_gid)
        job = cadence.job_dir('generate', self.snapshot)
        self.assertEqual(self.location(job)['used'], 'state directory')
        self.assertIn('uid={}'.format(self.account.pw_uid), self.location(job)['skipped'][0]['reason'])

    def test_a_missing_or_unsafe_override_is_skipped_then_the_default_is_used_and_all_is_recorded(self):
        self.install.chmod(0o775)
        missing = self.base / 'no-such-folder'
        with patch.dict(os.environ, {'TFGEN_JOB_ROOT': str(missing)}):
            job = cadence.job_dir('generate', self.snapshot)
        location = self.location(job)
        self.assertEqual(location['used'], 'state directory')
        self.assertEqual([item['candidate'] for item in location['skipped']], ['installation runtime', 'TFGEN_JOB_ROOT'])
        unsafe = self.base / 'unsafe'
        unsafe.mkdir()
        unsafe.chmod(0o775)
        with patch.dict(os.environ, {'TFGEN_JOB_ROOT': str(unsafe)}):
            location = self.location(cadence.job_dir('generate', self.snapshot))
        self.assertIn('mode=0775', location['skipped'][1]['reason'])

    def test_override_is_used_when_it_is_good_and_the_installation_is_not(self):
        self.install.chmod(0o775)
        chosen = self.base / 'chosen'
        chosen.mkdir(mode=0o755)
        with patch.dict(os.environ, {'TFGEN_JOB_ROOT': str(chosen)}):
            job = cadence.job_dir('generate', self.snapshot)
        self.assertEqual(self.location(job)['used'], 'TFGEN_JOB_ROOT')
        self.assertTrue(str(job).startswith(str(chosen.resolve())))

    def test_an_account_that_cannot_enter_a_candidate_makes_it_skipped(self):
        (self.base / 'outer').chmod(0o700)                    # root's but nobody cannot traverse it
        job = cadence.job_dir('generate', self.snapshot)
        location = self.location(job)
        self.assertEqual(location['used'], 'state directory')
        self.assertIn('installation runtime', location['skipped'][0]['candidate'])

    def test_an_existing_root_level_must_be_exactly_0755(self):
        runtime_dir = self.install / 'runtime'
        runtime_dir.mkdir(mode=0o750)
        runtime_dir.chmod(0o750)
        location = self.location(cadence.job_dir('generate', self.snapshot))
        self.assertEqual(location['used'], 'state directory')
        self.assertIn('mode 0755', location['skipped'][0]['reason'])
        runtime_dir.chmod(0o755)
        self.assertEqual(self.location(cadence.job_dir('generate', self.snapshot))['used'], 'installation runtime')

    def test_every_candidate_failing_is_one_error_listing_them_all(self):
        self.install.chmod(0o775)
        with patch.object(cadence, 'STATE_ROOT', self.base / 'nowhere'):
            with self.assertRaisesRegex(ValueError, r'No usable place.*installation runtime.*state directory'):
                cadence.job_dir('generate', self.snapshot)

    def test_open_trusted_dir_checks_and_opens_each_level_without_following_links(self):
        link = self.base / 'link'
        link.symlink_to(self.state, target_is_directory=True)
        fd = runtime.open_trusted_dir(link, 'x')                # a link is resolved first, then every level opened
        try:
            self.assertEqual(os.fstat(fd).st_ino, self.state.stat().st_ino)
        finally:
            os.close(fd)
        os.chown(str(self.state), 1234, 1234)
        with self.assertRaisesRegex(ValueError, 'uid=1234'):
            runtime.open_trusted_dir(link, 'x')


@unittest.skipUnless(IS_ROOT, 'needs root')
class R3ResolvedPathIsTheOnlyOneHandedOn(unittest.TestCase):
    def setUp(self):
        self.temp, self.base = _tmp('flux-r3-')
        self.addCleanup(self.temp.cleanup)

    def test_strict_check_examines_the_resolved_chain_not_the_name_it_was_given(self):
        real = self.base / 'real'
        real.mkdir(mode=0o755)
        planted = self.base / 'theirs'
        planted.mkdir(mode=0o777)                           # a directory the account can write ...
        os.chown(str(planted), 1234, 1234)
        link = planted / 'ws'                               # ... holds a link to the safe directory
        link.symlink_to(real, target_is_directory=True)
        self.assertIsNone(runtime.strict_path_problem(link, 'workspace'))      # judged where it really is
        self.assertIn('uid=1234', runtime.strict_path_problem(planted, 'workspace'))

    def test_write_cell_hands_the_resolved_checked_library_path_to_skill_in_root_mode(self):
        real = self.base / 'real-lib'
        real.mkdir(mode=0o755)
        link = self.base / 'lib-link'
        link.symlink_to(real, target_is_directory=True)
        technology = {'library_path': str(link), 'technology': 'T', 'technology_path': '/x', 'library': 'L'}
        seen = {}

        class Stop(Exception):
            pass

        def capture(source, workspace, directory, **kwargs):
            seen['source'] = source
            raise Stop

        job = self.base / 'job'
        job.mkdir()
        geometry = {'ports': [], 'polygons': [], 'vias': []}
        with patch.object(cadence, 'job_dir', return_value=job), patch.object(cadence, 'run_skill', side_effect=capture), \
                patch.object(runtime, 'permitted_library', return_value=real.resolve()):
            for user, expected in (('root', str(real.resolve())), ('nobody', str(link))):
                with self.assertRaises(Stop):
                    cadence.write_cell('Lib', 'Cell', str(self.base), technology, {'geometry': geometry}, {},
                                       runtime={'user': user, 'workspace': str(self.base)})
                (job / 'design.json').unlink()
                (job / 'geometry.json').unlink()
                self.assertIn(expected, seen['source'])
                if user == 'root':
                    self.assertNotIn(str(link), seen['source'])


class R4OneSnapshotThroughTheWholeGenerate(unittest.TestCase):
    def test_write_cell_reads_the_live_runtime_once_and_passes_that_one_down(self):
        snapshot = {'user': 'nobody', 'workspace': '/ws', 'virtuoso': '/x/virtuoso'}
        seen = {}

        class Stop(Exception):
            pass

        def permitted(*args, **kwargs):
            seen['permitted'] = kwargs['runtime']
            return Path('/lib')

        def job(label, runtime=None):
            seen['job'] = runtime
            raise Stop
        geometry = {'ports': [], 'polygons': [], 'vias': []}
        technology = {'library_path': '/lib', 'technology': 'T', 'technology_path': '/x', 'library': 'L'}
        with patch.object(cadence, 'ensure_runtime', return_value=snapshot) as live, \
                patch.object(runtime, 'permitted_library', side_effect=permitted), patch.object(cadence, 'job_dir', side_effect=job):
            with self.assertRaises(Stop):
                cadence.write_cell('Lib', 'Cell', '/ws', technology, {'geometry': geometry}, {})
        self.assertEqual(live.call_count, 1)
        self.assertIs(seen['permitted'], snapshot)
        self.assertIs(seen['job'], snapshot)

    def test_backend_generate_passes_its_one_snapshot_to_authorization_and_write_cell(self):
        import backend
        snapshot = {'user': 'nobody', 'workspace': '/ws', 'virtuoso': '/x/virtuoso'}
        seen = {}
        entry = {'workspace': '/ws', 'cds_lib': '/ws/cds.lib', 'available': True,
                 '_tech': {'library_path': '/lib', '_permission_context': None}}
        snapshot['cds_lib'] = '/ws/cds.lib'
        design = {'library': 'L', 'cell': 'Cell1'}

        def permitted(*args, **kwargs):
            seen['permitted'] = kwargs['runtime']
            return Path('/nonexistent-lib')
        with patch.object(backend, 'RUNTIME', snapshot), patch.object(backend, 'normalize_design', return_value=design), \
                patch.object(backend, '_preview_entry', return_value={'ok': True, 'errors': []}), \
                patch.dict(backend.LIBRARIES, {'L': entry}), patch('runtime_config.permitted_library', side_effect=permitted), \
                patch.object(backend, 'write_cell', side_effect=lambda *a, **k: seen.setdefault('write', k.get('runtime'))):
            backend.generate(design)
        self.assertIs(seen['permitted'], snapshot)
        self.assertIs(seen['write'], snapshot)

    def test_authorization_uses_the_snapshots_mapping_and_recorded_design_root(self):
        temp, base = _tmp('flux-r4-')
        self.addCleanup(temp.cleanup)
        ws = base / 'ws'
        ws.mkdir()
        (ws / 'cds.lib').write_text('x\n')
        other = base / 'other.lib'
        other.write_text('y\n')
        lib = ws / 'Design'
        lib.mkdir()
        technology = {'library_path': str(lib), 'library': 'Design', 'technology': 'Tech'}
        snapshot = {'user': 'nobody', 'virtuoso': str(base / 'v'), 'workspace': str(ws), 'cds_lib': str(ws / 'cds.lib'),
                    'design_root': str(base / 'elsewhere')}
        (base / 'elsewhere').mkdir()
        with self.assertRaisesRegex(ValueError, 'differs from the one this runtime executes'):
            runtime.permitted_library(str(lib), str(ws), technology, {'cds_lib': str(other)}, runtime=snapshot)
        with patch.dict(os.environ, {'TFGEN_DESIGN_ROOT': str(ws)}):         # the live variable no longer counts
            with self.assertRaisesRegex(ValueError, 'outside TFGEN_DESIGN_ROOT'):
                runtime.permitted_library(str(lib), str(ws), technology, None, runtime=snapshot)
        self.assertEqual(runtime.permitted_library(str(lib), str(ws), technology, None,
                                                   runtime=dict(snapshot, design_root=str(ws))), lib.resolve())

    def test_discover_runtime_records_the_design_root(self):
        temp, base = _tmp('flux-r4b-')
        self.addCleanup(temp.cleanup)
        (base / 'cds.lib').write_text('x\n')
        binary = base / 'virtuoso'
        binary.write_text('#!/bin/sh\n')
        binary.chmod(0o755)
        me = pwd.getpwuid(os.getuid()).pw_name
        with patch.dict(os.environ, {'PATH': str(base), 'TFGEN_RUN_USER': me, 'TFGEN_DESIGN_ROOT': str(base)}, clear=True), \
                patch.object(runtime, 'discover_source_process', return_value=None):
            if IS_ROOT:
                os.environ['TFGEN_RUN_USER'] = 'root'
            snapshot = runtime.discover_runtime(workspace=str(base))
        self.assertEqual(snapshot['design_root'], str(base))


class R6EmHintRestoredWithoutAHint(unittest.TestCase):
    def test_returning_to_a_handoff_whose_hint_is_gone_still_restores_its_fields(self):
        import emx_page

        class Var:
            def __init__(self, value=''):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value
        page = SimpleNamespace(v={k: Var() for k in ('freq_mode', 'freq_values', 'freq_start', 'freq_stop', 'freq_amount')},
                               discovery_text=Var())
        good = {'f_min_hz': 1e8, 'f0_hz': 4e9, 'f_max_hz': 12e9}
        emx_page.EMXPage._apply_em_hint(page, {'ds_handoff': {'id': 'A', 'em_hint': good}})
        page.v['freq_values'].set('5e9')
        emx_page.EMXPage._apply_em_hint(page, {'ds_handoff': {'id': 'B', 'em_hint': good}})
        page.v['freq_values'].set('6e9')
        for broken in (None, {}, {'f_max_hz': 'bad'}):
            emx_page.EMXPage._apply_em_hint(page, {'ds_handoff': {'id': 'A', 'em_hint': broken}})
            self.assertEqual(page.v['freq_values'].get(), '5e9')
            emx_page.EMXPage._apply_em_hint(page, {'ds_handoff': {'id': 'B', 'em_hint': good}})
            self.assertEqual(page.v['freq_values'].get(), '6e9')


@unittest.skipUnless(IS_ROOT, 'needs root')
class R7AFailingCandidateIsSkippedNotFatal(unittest.TestCase):
    def setUp(self):
        try:
            self.account = pwd.getpwnam('nobody')
        except KeyError:
            self.skipTest('nobody unavailable')
        self.temp, self.base = _tmp('flux-r7-')
        self.addCleanup(self.temp.cleanup)
        self.ws = self.base / 'ws'
        self.ws.mkdir()
        self.state = self.base / 'state'
        self.state.mkdir(mode=0o755)
        self.install = self.base / 'install'
        self.install.mkdir(mode=0o755)
        self.snapshot = {'workspace': str(self.ws), 'user': 'nobody'}
        for patcher in (patch.object(cadence, 'ROOT', self.install), patch.object(cadence, 'STATE_ROOT', self.state)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def location(self, job):
        return json.loads((job / 'job-location.json').read_text())

    def test_no_space_when_making_the_job_directory_moves_on_to_the_next_candidate(self):
        import errno
        real_mkdir = os.mkdir
        runtime_dir = str(self.install.resolve() / 'runtime')

        def failing(path, mode=0o777, *, dir_fd=None):
            if dir_fd is not None and '_review_' in str(path) and os.readlink('/proc/self/fd/%d' % dir_fd) == runtime_dir:
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real_mkdir(path, mode, dir_fd=dir_fd)
        with patch.object(cadence.os, 'mkdir', side_effect=failing):
            job = cadence.job_dir('review', self.snapshot)
        location = self.location(job)
        self.assertEqual(location['used'], 'state directory')
        self.assertEqual(location['skipped'][0]['candidate'], 'installation runtime')
        self.assertIn('No space left', location['skipped'][0]['reason'])
        self.assertEqual(list((self.install / 'runtime').iterdir()), [])          # nothing half-made left behind

    def test_a_failure_handing_over_or_recording_the_job_also_moves_on(self):
        real_chown = os.fchown
        calls = []

        def failing(fd, uid, gid):
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError(1, 'Operation not permitted')
            return real_chown(fd, uid, gid)
        with patch.object(cadence.os, 'fchown', side_effect=failing):
            job = cadence.job_dir('review', self.snapshot)
        self.assertEqual(self.location(job)['used'], 'state directory')
        self.assertIn('Operation not permitted', self.location(job)['skipped'][0]['reason'])
        self.assertEqual(list((self.install / 'runtime').iterdir()), [])
        real_write = jobfiles.write_new
        failed = []

        def record_fails(directory, name, *args, **kwargs):
            if name == 'job-location.json' and not failed:
                failed.append(1)
                raise jobfiles.JobFileError('cannot record')
            return real_write(directory, name, *args, **kwargs)
        with patch.object(jobfiles, 'write_new', side_effect=record_fails):
            job = cadence.job_dir('review', self.snapshot)
        self.assertEqual(self.location(job)['used'], 'state directory')
        self.assertIn('cannot record', self.location(job)['skipped'][0]['reason'])

    def test_an_empty_override_is_skipped_and_never_the_current_directory(self):
        self.install.chmod(0o775)                                   # the installation candidate is unusable
        elsewhere = self.base / 'cwd'
        elsewhere.mkdir(mode=0o755)
        before = Path.cwd()
        try:
            os.chdir(str(elsewhere))
            with patch.dict(os.environ, {'TFGEN_JOB_ROOT': ''}):
                job = cadence.job_dir('review', self.snapshot)
        finally:
            os.chdir(str(before))
        location = self.location(job)
        self.assertEqual(location['used'], 'state directory')
        self.assertEqual([i['candidate'] for i in location['skipped']], ['installation runtime', 'TFGEN_JOB_ROOT'])
        self.assertIn('empty override', location['skipped'][1]['reason'])
        self.assertEqual(list(elsewhere.iterdir()), [])             # nothing was created in the current directory


class R8GenerateAndCatalogueUseOneSnapshot(unittest.TestCase):
    def _backend(self):
        import backend
        return backend

    def test_a_context_refreshed_between_preview_and_write_is_refused(self):
        backend = self._backend()
        first = {'user': 'nobody', 'workspace': '/ws-a', 'cds_lib': '/ws-a/cds.lib', 'virtuoso': '/x'}
        second = dict(first, workspace='/ws-b', cds_lib='/ws-b/cds.lib')
        entry_a = {'workspace': '/ws-a', 'cds_lib': '/ws-a/cds.lib', 'available': True,
                   '_tech': {'library_path': '/lib', '_permission_context': None}}
        entry_b = dict(entry_a, workspace='/ws-b', cds_lib='/ws-b/cds.lib')
        design = {'library': 'L', 'cell': 'Cell1'}
        written = []

        def refresh_during_preview(normalized, entry):
            backend.RUNTIME = second                    # another load_context finished meanwhile
            backend.LIBRARIES['L'] = entry_b
            return {'ok': True, 'errors': [], 'warnings': []}
        with patch.object(backend, 'RUNTIME', first), patch.dict(backend.LIBRARIES, {'L': entry_a}), \
                patch.object(backend, 'normalize_design', return_value=design), \
                patch.object(backend, '_preview_entry', side_effect=refresh_during_preview), \
                patch.object(backend, 'write_cell', side_effect=lambda *a, **k: written.append(k)):
            result = backend.generate(design)
        self.assertFalse(result['ok'])
        self.assertEqual(result['errors'][0]['code'], 'context_changed')
        self.assertIn('Preview the design again', result['errors'][0]['message'])
        self.assertEqual(written, [])

    def test_an_entry_of_another_workspace_or_mapping_than_the_snapshot_is_refused(self):
        backend = self._backend()
        snapshot = {'user': 'nobody', 'workspace': '/ws-a', 'cds_lib': '/ws-a/cds.lib', 'virtuoso': '/x'}
        design = {'library': 'L', 'cell': 'Cell1'}
        for entry_paths in (('/ws-b', '/ws-a/cds.lib'), ('/ws-a', '/ws-a/other.lib')):
            entry = {'workspace': entry_paths[0], 'cds_lib': entry_paths[1], 'available': True,
                     '_tech': {'library_path': '/lib'}}
            with patch.object(backend, 'RUNTIME', snapshot), patch.dict(backend.LIBRARIES, {'L': entry}), \
                    patch.object(backend, 'normalize_design', return_value=design), \
                    patch.object(backend, '_preview_entry', return_value={'ok': True, 'errors': [], 'warnings': []}), \
                    patch.object(backend, 'write_cell') as writer:
                result = backend.generate(design)
            self.assertEqual(result['errors'][0]['code'], 'context_changed', entry_paths)
            writer.assert_not_called()

    def test_load_context_hands_its_snapshot_to_the_catalogue_without_a_second_discovery(self):
        backend = self._backend()
        import cadence
        snapshot = {'user': 'nobody', 'workspace': '/ws', 'cds_lib': '/ws/cds.lib', 'virtuoso': '/x', 'environment': {}}
        seen = {}

        def catalogue(workspace, cds_lib=None, runtime=None):
            seen['runtime'] = runtime
            return []
        with patch.object(cadence, 'configure_context', return_value=snapshot) as discovery, \
                patch.object(cadence, 'list_libraries', side_effect=catalogue):
            with self.assertRaisesRegex(ValueError, 'No design library with a technology'):
                backend.load_context()
        self.assertIs(seen['runtime'], snapshot)
        self.assertEqual(discovery.call_count, 1)

    def test_list_libraries_given_a_snapshot_never_discovers_again(self):
        snapshot = {'user': 'nobody', 'workspace': '/ws'}
        with patch.object(cadence, 'configure_context') as discovery, \
                patch.object(cadence, 'job_dir', side_effect=RuntimeError('stop')) as job:
            with self.assertRaises(RuntimeError):
                cadence.list_libraries('/ws', runtime=snapshot)
        discovery.assert_not_called()
        self.assertIs(job.call_args.kwargs['runtime'], snapshot)


class QuickModelWithoutFitterContract(unittest.TestCase):
    """Without a model fitter quick_model keeps its result shape and never raises."""

    def test_reports_fmp_unavailable_with_the_design_digest(self):
        import flux_api
        no_fitter = patch.dict(os.environ, {'FLUX_FMP_ROOT': ''})      # named but empty: no search
        no_fitter.start()
        self.addCleanup(no_fitter.stop)
        design = dict(model='differential_inductor', parameters={})
        out = flux_api.quick_model(design)
        self.assertEqual(out['status'], 'fmp_unavailable')
        self.assertEqual(out['design_sha256'], flux_api.design_digest(design))
        self.assertEqual(out['structure'], 'differential_inductor')

    def test_bad_input_is_invalid_input_and_never_raises(self):
        import flux_api
        for bad in (None, 5, 'x', dict(model='no_such_model', parameters={})):
            out = flux_api.quick_model(bad)
            self.assertEqual(out['status'], 'invalid_input', bad)
            self.assertTrue(out['errors'], bad)
