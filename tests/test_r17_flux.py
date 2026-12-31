"""r17: EMX as root, EMX license self-check / fallback, unapproved process files, readable-path errors, DS hand-off
without geometry, top thick coil metal, single UI language."""
import copy
import json
import os
import pwd
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import backend
import ds_handoff
import emx_adapter
import emx_page
import runtime_config
import technology


def _tmp(test):
    folder = tempfile.mkdtemp(prefix='r17-flux-', dir=os.environ.get('TMPDIR'))
    test.addCleanup(shutil.rmtree, folder, True)
    return Path(folder)


def _me():
    """A runtime naming the account the tests run as (its own design user), allowed to run EMX."""
    return dict(user=pwd.getpwuid(os.geteuid()).pw_name, environment={}, env_file=None, helper_dirs=[])


def _script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!/bin/sh\n' + body + '\n')
    path.chmod(0o755)
    return path


LICENSED = 'case "$1" in --version) echo "EMX version {v}";; --license) echo "Trying FlexNet feature \\"X\\"...OK";; esac\nexit 0'
UNLICENSED = ('case "$1" in --version) echo "EMX version {v}";; --license) echo "emx: ERROR (LMF-02005): License call '
              'failed for feature EMX_Solver";; esac\nexit 0')


class RootPolicyTests(unittest.TestCase):
    def test_root_design_user_allowed_by_default_refused_by_flag(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('TFGEN_ALLOW_ROOT', None)
            with mock.patch.object(runtime_config, '_config_value', return_value=None):
                self.assertTrue(runtime_config.root_native_allowed({'user': 'root'})[0])
                with mock.patch.dict(os.environ, {'TFGEN_ALLOW_ROOT': '0'}):
                    allowed, why = runtime_config.root_native_allowed({'user': 'root'})
                self.assertFalse(allowed)
                self.assertIn('TFGEN_ALLOW_ROOT=0', why)
                with mock.patch.dict(os.environ, {'TFGEN_ALLOW_ROOT': '1'}):
                    self.assertEqual(runtime_config.root_native_allowed({'user': 'root'}), (True, 'TFGEN_ALLOW_ROOT=1'))
            # flux_config.sh can refuse it too
            with mock.patch.object(runtime_config, '_config_value', return_value='0'):
                self.assertFalse(runtime_config.root_native_allowed({'user': 'root'})[0])

    def test_non_root_user_is_unaffected(self):
        with mock.patch.dict(os.environ, {'TFGEN_ALLOW_ROOT': '0'}):
            self.assertEqual(runtime_config.root_native_allowed({'user': 'no_such_user_r17'}), (True, None))

    def test_root_runs_its_own_emx_without_runuser_and_with_umask_022(self):
        runtime = dict(user='root', environment={}, env_file=None, helper_dirs=[])
        with mock.patch.object(emx_adapter.os, 'geteuid', return_value=0):
            command, _ = emx_adapter._native_command(['emx', '--version'], runtime)
        self.assertNotIn('runuser', ' '.join(command[:2]))
        self.assertEqual(command[0], '/bin/bash')
        self.assertIn('umask 022', command[2])

    def test_root_drops_to_another_design_user_with_runuser(self):
        runtime = dict(user='nobody', environment={}, env_file=None, helper_dirs=[])
        with mock.patch.object(emx_adapter.os, 'geteuid', return_value=0), \
                mock.patch.object(emx_adapter.shutil, 'which', return_value='/sbin/runuser'):
            command, _ = emx_adapter._native_command(['emx'], runtime)
        self.assertEqual(command[:4], ['/sbin/runuser', '-u', 'nobody', '--'])


class LicenseProbeTests(unittest.TestCase):
    def setUp(self):
        self.root = _tmp(self)
        emx_adapter._PROBE_CACHE.clear()
        self.addCleanup(emx_adapter._PROBE_CACHE.clear)
        patcher = mock.patch.dict(os.environ, {'TFGEN_EMX_LICENSE_PROBE': '1', 'TFGEN_ALLOW_ROOT': '1'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_probe_reads_version_and_license_failure_even_with_exit_zero(self):
        bad = _script(self.root / 'EMX' / 'bin' / 'emx', UNLICENSED.format(v='6.0'))
        probe = emx_adapter.probe_emx(str(bad), _me())
        self.assertEqual(probe['version'], '6.0')
        self.assertFalse(probe['licensed'])
        self.assertIn('LMF-02005', probe['detail'])
        good = _script(self.root / 'EMX' / 'emx64-5.7' / 'emx', LICENSED.format(v='5.7'))
        self.assertTrue(emx_adapter.probe_emx(str(good), _me())['licensed'])

    def test_unlicensed_detected_emx_falls_back_to_a_licensed_sibling_version(self):
        bad = _script(self.root / 'EMX' / 'bin' / 'emx', UNLICENSED.format(v='6.0'))
        _script(self.root / 'EMX' / 'emx64-5.7' / 'emx', LICENSED.format(v='5.7'))
        chosen, probe, warnings = emx_adapter.choose_licensed_emx(str(bad), _me())
        self.assertTrue(chosen.endswith('emx64-5.7/emx'))
        self.assertEqual(probe['version'], '5.7')
        self.assertIn('failed its license self-check', warnings[0])

    def test_no_licensed_version_is_a_clear_error_and_explicit_choice_is_not_probed(self):
        bad = _script(self.root / 'EMX' / 'bin' / 'emx', UNLICENSED.format(v='6.0'))
        with self.assertRaisesRegex(ValueError, 'No licensed EMX found.*LMF-02005'):
            emx_adapter.choose_licensed_emx(str(bad), _me())
        chosen, probe, warnings = emx_adapter.choose_licensed_emx(str(bad), explicit=True)
        self.assertEqual((chosen, probe['licensed'], warnings), (str(bad), None, []))

    def test_probe_can_be_switched_off(self):
        bad = _script(self.root / 'EMX' / 'bin' / 'emx', 'exit 1')
        with mock.patch.dict(os.environ, {'TFGEN_EMX_LICENSE_PROBE': '0'}):
            self.assertIsNone(emx_adapter.probe_emx(str(bad))['licensed'])


class ProcessApprovalTests(unittest.TestCase):
    def setUp(self):
        self.root = _tmp(self)
        emx_adapter._PROBE_CACHE.clear()
        self.addCleanup(emx_adapter._PROBE_CACHE.clear)
        install = self.root / 'install'
        self.emx = _script(install / 'emx', LICENSED.format(v='5.7'))
        self.strmout = _script(install / 'strmout', 'exit 0')
        procs = self.root / 'procs'
        procs.mkdir()
        self.proc = procs / 'tech_experimental.proc'
        self.proc.write_text('fixture\n')
        (procs / 'CANDIDATE.json').write_text(json.dumps({'status': 'NOT_APPROVED_AS_DEFAULT', 'candidate': str(self.proc),
                                                           'warning': 'Experimental assumptions.'}))
        (install / 'map.layermap').write_text('M9 drawing 169 2\n')
        self.config = install / 'emxconfig.il'
        self.config.write_text('EMX_path="."\nEMX_layer_table=\'(("Tech" "map.layermap"))\n'
                               'EMX_process_path=\'(("Tech" "%s"))\nEMX_process_name=\'(("Tech" "tech_experimental.proc"))\n'
                               % procs)
        self.runtime = dict(_me(), workspace=str(self.root))
        patcher = mock.patch.dict(os.environ, {'TFGEN_ALLOW_ROOT': '1'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def discover(self, **extra):
        overrides = dict(config_file=str(self.config), strmout_executable=str(self.strmout), **extra)
        return emx_adapter.discover_config('Tech', self.runtime, overrides, environment={})

    def test_unapproved_process_is_used_and_its_status_recorded(self):
        found = self.discover()
        self.assertEqual(found['process_file'], str(self.proc.resolve()))
        self.assertEqual((found['process']['source'], found['process']['status'], found['process']['note']),
                         ('auto', 'NOT_APPROVED_AS_DEFAULT', 'Experimental assumptions.'))
        self.assertEqual(found['emx_version'], '5.7')
        text = emx_page.discovery_summary(found)
        self.assertIn('version 5.7', text)
        self.assertIn('Process file found automatically: emxconfig.il entry Tech', text)
        self.assertIn('Its status: NOT_APPROVED_AS_DEFAULT - Experimental assumptions.', text)

    def test_explicit_choice_of_the_same_file_differs_only_in_its_source(self):
        auto, user = self.discover(), self.discover(process_file=str(self.proc))
        self.assertEqual(user['process_file'], auto['process_file'])
        self.assertEqual(user['process']['source'], 'user')
        differ = {key for key in auto if auto[key] != user.get(key)}
        self.assertEqual(differ, {'process', 'process_source', 'tool_sources'})
        self.assertEqual({key for key in auto['process'] if auto['process'][key] != user['process'][key]}, {'source', 'found_by'})
        self.assertIn('Process file given by EMX setting process_file.', emx_page.discovery_summary(user))


class AccessProblemTests(unittest.TestCase):
    def test_log_paths_and_technology_are_named(self):
        root = _tmp(self)
        (root / 'ocean.log').write_text(
            "\\w *WARNING* '/ws/cds.lib', Line 1: Cannot find file '/srv/owner/workspace/cds.lib'.\n"
            "\\w *WARNING* (TECH-2000152): The attached technology library 'techX' for design library 'D' was not found.\n")
        mapping = root / 'cds.lib'
        mapping.write_text('DEFINE D ./D\n')
        text = technology.access_problem(root, mapping, {'user': 'nobody'})
        self.assertIn('The design user nobody cannot read /srv/owner/workspace/cds.lib', text)
        self.assertIn('technology library techX', text)
        self.assertIn('TFGEN_RUN_USER', text)

    def test_nothing_to_say_without_evidence(self):
        root = _tmp(self)
        mapping = root / 'cds.lib'
        mapping.write_text('DEFINE D ./D\n')
        self.assertEqual(technology.access_problem(root, mapping, {'user': 'no_such_user_r17'}), '')


def _stack(rows):
    return {'layers': [dict(name=n, order=i, sheet_resistance=r) for i, (n, r) in enumerate(rows)]}


class ThickMetalTests(unittest.TestCase):
    def test_top_thick_metal_is_the_coil_default(self):
        six_metals = _stack([('M1', .008), ('M2', .008), ('M3', .008), ('M4', .008), ('M5', .008), ('M6', .004)])
        self.assertEqual(backend.thick_metal(six_metals), 'M6')
        self.assertEqual(backend.layer_defaults(backend.coil_anchored(six_metals), 'differential_inductor')['body'], 'M6')
        self.assertEqual(backend.layer_defaults(six_metals, 'differential_inductor')['body'], 'M5')     # API default kept
        self.assertEqual(backend.layer_defaults(backend.coil_anchored(six_metals), 'differential_inductor')['ring'], 'M5')
        nine_metals = _stack([('M%d' % i, .08) for i in range(1, 8)] + [('M8', .02), ('M9', .02), ('AP', None)])
        self.assertEqual(backend.thick_metal(nine_metals), 'M9')
        before = {'body': 'M9', 'crossing': 'M8', 'pgs': 'M1'}
        self.assertIs(backend.coil_anchored(nine_metals), nine_metals)
        defaults = backend.layer_defaults(backend.coil_anchored(nine_metals), 'differential_inductor')
        self.assertEqual({k: defaults[k] for k in before}, before)        # unchanged where M9 is second from the top

    def test_without_resistances_the_old_rule_holds(self):
        plain = {'layers': [dict(name='M%d' % i, order=i) for i in range(1, 5)]}
        self.assertIsNone(backend.thick_metal(plain))
        self.assertEqual(backend.layer_defaults(plain)['body'], 'M3')


class GeometryFreeHandoffTests(unittest.TestCase):
    SCHEMA = {'width': {'type': 'float'}, 'turns': {'type': 'int'}, 'center_tap': {'type': 'boolean'},
              'pgs_shape': {'type': 'enum'}}

    def test_unwrap_accepts_flags_only_and_no_layers(self):
        design, handoff = ds_handoff.unwrap({'schema': 'ds.flux_handoff.v1', 'design': {
            'model': 'differential_inductor', 'parameters': {'center_tap': True}, 'library': 'W', 'cell': 'c'},
            'ds_handoff': {'geometry': 'none', 'em_hint': {'f0_hz': 9e9}}})
        self.assertEqual(design['parameters'], {'center_tap': True})
        self.assertTrue(ds_handoff.geometry_free(design, handoff, self.SCHEMA))
        bare, _ = ds_handoff.unwrap({'schema': 'ds.flux_handoff.v1', 'ds_handoff': {'structure': 'differential_inductor'}})
        self.assertEqual(bare, {'model': 'differential_inductor', 'parameters': {}})

    def test_old_package_with_sizes_is_not_geometry_free(self):
        self.assertFalse(ds_handoff.geometry_free({'parameters': {'width': 7, 'center_tap': True}}, {}, self.SCHEMA))

    def test_sizes_come_from_the_users_draft(self):
        out, taken = ds_handoff.complete_sizes({'center_tap': True}, self.SCHEMA, {'width': 11.0, 'turns': '', 'pgs_shape': 'x'})
        self.assertEqual(out, {'center_tap': True, 'width': 11.0, 'pgs_shape': 'x'})
        self.assertEqual(taken, ['width'])

    def test_choices_take_the_structure_default_not_the_old_file_fallback(self):
        schema = dict(self.SCHEMA, leg_quantization={'type': 'enum', 'default': 'exact', 'import_default': 'legacy'})
        out, taken = ds_handoff.complete_sizes({}, schema, None, {'leg_quantization': 'exact'})
        self.assertEqual(out, {'leg_quantization': 'exact'})
        self.assertEqual(taken, [])


class HandoffUITests(unittest.TestCase):
    def controller(self):
        from test_ui_passive_models import passive_ui
        controller = passive_ui('differential_inductor')
        controller.vars['library'].set('ExampleDesign')
        return controller

    def _apply(self, controller, source):
        with mock.patch('backend.normalize_design', side_effect=copy.deepcopy), \
                mock.patch.object(controller, 'switch_model'), mock.patch.object(controller, '_save_body_draft'), \
                mock.patch.object(controller, 'invalidate'):
            return controller.apply_design(source)

    def test_geometry_free_handoff_keeps_the_users_sizes_and_applies_the_flags(self):
        controller = self.controller()
        controller.vars['width'].set(11.5)
        controller.vars['turns'].set(2)
        source = {'schema': 'ds.flux_handoff.v1',
                  'design': {'model': 'differential_inductor', 'parameters': {'center_tap': True, 'pgs_enabled': False},
                             'library': 'ExampleDesign', 'cell': 'L_TANK_x'},
                  'ds_handoff': {'id': 'u-2', 'geometry': 'none', 'em_hint': {'f_min_hz': 1e8, 'f_max_hz': 2e10, 'f0_hz': 9e9}}}
        report = self._apply(controller, source)
        self.assertEqual(controller.vars['width'].get(), 11.5)
        self.assertEqual(controller.vars['turns'].get(), 2)
        self.assertIs(controller.vars['center_tap'].get(), True)
        self.assertIs(controller.vars['pgs_enabled'].get(), False)
        self.assertEqual(report['sizes_from'], 'your draft')
        self.assertEqual(controller.ds_handoff['em_hint']['f0_hz'], 9e9)


class HandoffAtStartTests(unittest.TestCase):
    def test_a_handoff_given_at_start_is_applied_and_load_json_is_not(self):
        from test_ui_passive_models import passive_ui
        source = {'schema': 'ds.flux_handoff.v1',
                  'design': {'model': 'differential_inductor', 'parameters': {'center_tap': True},
                             'library': 'ExampleDesign', 'cell': 'L_TANK_x'},
                  'ds_handoff': {'id': 'u-3', 'geometry': 'none'}}
        folder = _tmp(self)
        path = folder / 'h.json'
        path.write_text(json.dumps(source))
        for at_start, applied in ((True, 1), (False, 0)):
            controller = passive_ui('differential_inductor')
            controller.vars['library'].set('ExampleDesign')
            report = {'ds_handoff': {'id': 'u-3'}, 'sizes_from': 'structure defaults'}
            with mock.patch.object(controller, 'apply_design', return_value=report), \
                    mock.patch.object(controller, 'local_errors', return_value=[]), \
                    mock.patch.object(controller, 'apply_parameters') as apply:
                controller.load_design_file(str(path), at_start=at_start)
            self.assertEqual(apply.call_count, applied)
            self.assertIn('sizes from structure defaults', controller.status.get())


class SingleLanguageTests(unittest.TestCase):
    def test_emx_page_messages_are_english_only(self):
        text = (Path(emx_page.__file__)).read_text(encoding='utf-8')
        self.assertFalse(any('一' <= ch <= '鿿' for ch in text))
        self.assertIn('FMP_APP', emx_page.fmp_app_problem(None) or 'FMP_APP')


class RunIdentityGateTests(unittest.TestCase):
    """With TFGEN_ALLOW_ROOT=0 the solve was refused but auto-discovery still ran
    ``emx --version`` and ``emx --license`` as root (two subprocess calls after the gate said no)."""

    def setUp(self):
        self.root = _tmp(self)
        emx_adapter._PROBE_CACHE.clear()
        self.addCleanup(emx_adapter._PROBE_CACHE.clear)
        patcher = mock.patch.dict(os.environ, {'TFGEN_EMX_LICENSE_PROBE': '1'})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.emx = _script(self.root / 'EMX' / 'bin' / 'emx', LICENSED.format(v='6.0'))
        _script(self.root / 'EMX' / 'emx64-5.7' / 'emx', LICENSED.format(v='5.7'))
        self.strmout = _script(self.root / 'strmout', 'exit 0')
        self.root_user = pwd.getpwuid(0).pw_name
        for name in ('run', 'Popen', 'check_output', 'call', 'check_call'):
            spy = mock.patch.object(emx_adapter.subprocess, name, side_effect=AssertionError('subprocess.' + name))
            setattr(self, name, spy.start())
            self.addCleanup(spy.stop)

    def assertNothingStarted(self):
        for name in ('run', 'Popen', 'check_output', 'call', 'check_call'):
            self.assertEqual(getattr(self, name).call_count, 0, name)

    def refused_cases(self):
        root_off = dict(user=self.root_user, environment={}, env_file=None, helper_dirs=[])
        unconfirmed = dict(user='', environment={}, env_file=None, helper_dirs=[])
        unknown = dict(user='no_such_user_r17', environment={}, env_file=None, helper_dirs=[])
        return [('TFGEN_ALLOW_ROOT=0', root_off, {'TFGEN_ALLOW_ROOT': '0'}),
                ('cannot be confirmed', unconfirmed, {}),
                ('does not exist', unknown, {})]

    def test_refused_identity_runs_no_probe_and_asks_for_an_explicit_choice(self):
        for why, runtime, env in self.refused_cases():
            with self.subTest(why=why), mock.patch.dict(os.environ, env), \
                    mock.patch.object(emx_adapter.os, 'geteuid', return_value=0), \
                    mock.patch.object(runtime_config, '_config_value', return_value=None):
                with self.assertRaisesRegex(emx_adapter.NativeIdentityError, why + '.*choose the EMX program explicitly'):
                    emx_adapter.probe_emx(str(self.emx), runtime)
                with self.assertRaises(emx_adapter.NativeIdentityError):
                    emx_adapter.choose_licensed_emx(str(self.emx), runtime)
                with self.assertRaises(emx_adapter.NativeIdentityError):     # the solve's entry: same rule
                    emx_adapter._native_command([str(self.emx), '--version'], runtime)
                if runtime['user']:                     # without a user the hints read nothing native at all
                    with self.assertRaises(emx_adapter.NativeIdentityError):
                        emx_adapter._native_tool_hints(dict(runtime, env_file=str(self.root / 'env.sh')))
                self.assertNothingStarted()

    def test_auto_discovery_refused_but_an_explicit_choice_is_used_without_running_it(self):
        runtime = dict(user=self.root_user, environment={}, env_file=str(self.root / 'env.sh'), helper_dirs=[],
                       workspace=str(self.root))
        with mock.patch.dict(os.environ, {'TFGEN_ALLOW_ROOT': '0'}), \
                mock.patch.object(emx_adapter.os, 'geteuid', return_value=0), \
                mock.patch.object(runtime_config, '_config_value', return_value=None):
            with self.assertRaisesRegex(ValueError, 'No EMX process was started'):
                emx_adapter.discover_config('Tech', runtime, dict(strmout_executable=str(self.strmout),
                                                                  emx_executable=None),
                                            environment={'EMX_path': str(self.emx.parent)})
            chosen, probe, warnings = emx_adapter.choose_licensed_emx(str(self.emx), runtime, explicit=True)
            self.assertEqual((chosen, probe['licensed'], warnings), (str(self.emx), None, []))
        self.assertNothingStarted()

    def test_confirmed_identities_pass(self):
        with mock.patch.dict(os.environ, {'TFGEN_ALLOW_ROOT': '1'}), \
                mock.patch.object(emx_adapter.os, 'geteuid', return_value=0):
            self.assertIsNone(emx_adapter.native_identity_blocker({'user': self.root_user}))
        with mock.patch.object(emx_adapter.os, 'geteuid', return_value=4321):
            self.assertIsNone(emx_adapter.native_identity_blocker({}))       # a non-root Flux runs as itself


if __name__ == '__main__':
    unittest.main()
