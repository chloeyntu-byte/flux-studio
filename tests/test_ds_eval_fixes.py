"""Regression tests for fixes found while trialling Flux with an external design tool (runtime discovery, run products,
hand-off records and import)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runtime_config as runtime
import emx_adapter


class KeepCadenceSymlinks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='flux-symlinks-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name) / 'cadence'
        self.real = root / 'tools.lnx86/dfII/bin/cdnWrapperWithOA'
        self.real.parent.mkdir(parents=True)
        self.real.write_text('#!/bin/sh\n')
        self.real.chmod(0o755)
        (self.real.parent / 'strmout').write_text('#!/bin/sh\n')
        (self.real.parent / 'strmout').chmod(0o755)
        (root / 'bin').mkdir()
        self.link = root / 'bin/virtuoso'
        self.link.symlink_to(self.real)
        self.strmlink = root / 'bin/strmout'
        self.strmlink.symlink_to(self.real.parent / 'strmout')

    def test_executable_keeps_symlink_and_name(self):
        self.assertEqual(runtime._executable(str(self.link), None), str(self.link))
        self.assertEqual(runtime._executable('virtuoso', str(self.link.parent)), str(self.link))

    def test_helper_dirs_still_find_installation_and_keep_link_dir(self):
        dirs = runtime.helper_directories(str(self.link))
        self.assertIn(str(self.real.parent), dirs)
        self.assertIn(str(self.link.parent), dirs)

    def test_emx_adapter_keeps_tool_symlinks(self):
        self.assertEqual(emx_adapter._file(str(self.strmlink), 'x', executable=True), str(self.strmlink))
        # a data file is still resolved
        data = Path(self.temp.name) / 'data.txt'
        data.write_text('x')
        alias = Path(self.temp.name) / 'alias.txt'
        alias.symlink_to(data)
        self.assertEqual(emx_adapter._file(str(alias), 'x'), str(data.resolve()))

    def test_related_emx_configs_found_from_symlinked_virtuoso(self):
        product = Path(self.temp.name) / 'EMX_install'
        cfg = product / 'emxinterface/emxskill/emxconfig.il'
        cfg.parent.mkdir(parents=True)
        cfg.write_text('EMX_program = "emx"\n')
        found = emx_adapter._related_emx_configs(str(self.link))
        self.assertIn(cfg.resolve(), found)


class RootOwnsWorkspace(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='flux-workspace-')
        self.addCleanup(self.temp.cleanup)
        self.ws = Path(self.temp.name)
        (self.ws / 'cds.lib').write_text('DEFINE d d\n')
        binary = self.ws / 'bin/virtuoso'
        binary.parent.mkdir()
        binary.write_text('#!/bin/sh\n')
        binary.chmod(0o755)
        self.env = {'PATH': str(binary.parent)}
        self.users = {0: SimpleNamespace(pw_uid=0, pw_name='root'), 1234: SimpleNamespace(pw_uid=1234, pw_name='someone')}
        me = os.stat(str(self.ws)).st_uid
        self.me = me

    def _discover(self, uid):
        users = dict(self.users)
        users[uid] = SimpleNamespace(pw_uid=uid, pw_name='root' if uid == 0 else 'u%d' % uid)
        root_project = SimpleNamespace(stat=lambda: SimpleNamespace(st_uid=0), parent=self.ws)
        with patch.dict(os.environ, self.env, clear=True), patch.object(runtime.os, 'geteuid', return_value=0), \
                patch.object(runtime.os, 'getuid', return_value=uid), patch.object(runtime, 'ROOT', root_project), \
                patch.object(runtime, 'discover_source_process', return_value=None), \
                patch.object(runtime.pwd, 'getpwuid', side_effect=lambda u: users[u]), \
                patch.object(runtime.pwd, 'getpwnam', side_effect=lambda n: next(x for x in users.values() if x.pw_name == n)):
            return runtime.discover_runtime(workspace=str(self.ws))

    def test_root_running_in_root_owned_workspace_is_allowed(self):
        snapshot = self._discover(self.me)
        self.assertEqual(snapshot['user'], 'u%d' % self.me if self.me else 'root')

    def test_workspace_of_another_user_is_still_refused_with_reason(self):
        with self.assertRaises(ValueError) as caught:
            self._discover(self.me + 4321)
        self.assertIn('Cannot choose the design user', str(caught.exception))
        self.assertIn('TFGEN_RUN_USER', str(caught.exception))


class RunProductsOutsideInstallation(unittest.TestCase):
    def test_cache_dir_follows_xdg_then_home(self):
        with patch.dict(os.environ, {'XDG_CACHE_HOME': '/xdg/cache'}):
            self.assertEqual(runtime.user_cache_dir(), Path('/xdg/cache/flux'))
        with patch.dict(os.environ, {'HOME': '/users/someone'}, clear=True):
            self.assertEqual(runtime.user_cache_dir(), Path('/users/someone/.cache/flux'))

    def test_callback_error_log_goes_to_cache_not_installation(self):
        import re
        source = (Path(__file__).resolve().parents[1] / 'app.py').read_text()
        self.assertNotIn("ROOT / 'ui_diagnostics.log'", source)
        self.assertIn("runtime_config.user_cache_dir() / 'ui_diagnostics.log'", source)

    def test_job_dir_goes_to_workspace_when_known(self):
        import cadence
        from types import SimpleNamespace
        account = SimpleNamespace(pw_uid=os.getuid(), pw_name='x')
        with tempfile.TemporaryDirectory(prefix='flux-jobdir-') as tmp:
            (label, start, levels, trusted), = cadence._job_candidates({'workspace': tmp}, account)
            self.assertEqual(start, Path(tmp))
            self.assertEqual([name for name, _, _ in levels], [cadence.ROOT.name + '_runtime', 'jobs'])
            self.assertFalse(trusted)
            # without a workspace the old location is kept (nothing else known)
            self.assertEqual(cadence._job_candidates({}, account)[0][1:3], (cadence.ROOT, [('runtime', 0o700, 'account')]))


class NoHostPaths(unittest.TestCase):
    def test_no_machine_paths_left_in_code(self):
        root = Path(__file__).resolve().parents[1]
        for name in ('emx_page.py', 'runtime_config.py', 'nport_checks.py', 'flux_quick.py'):
            text = (root / name).read_text()
            self.assertNotIn('/' + 'home/', text, name)

    def test_bridge_env_found_beside_flux_or_path_else_none(self):
        with tempfile.TemporaryDirectory(prefix='flux-env-') as tmp:
            tmp = Path(tmp)
            (tmp / 'flux').mkdir()
            with patch.object(runtime, 'CONFIG_ROOT', tmp / 'flux'), patch.dict(os.environ, {'PATH': str(tmp / 'nowhere')}):
                self.assertIsNone(runtime.default_cadence_env())
                (tmp / 'cadence_bridge_env.sh').write_text('')
                self.assertEqual(runtime.default_cadence_env(), str(tmp / 'cadence_bridge_env.sh'))


class EmHintPrefillsEmxFrequencies(unittest.TestCase):
    HINT = {'f_min_hz': 100000000.0, 'f_max_hz': 12840000000.000002, 'f0_hz': 4280000000.0000005,
            'band_hz': [4280000000.0000005] * 2, 'edge_um': 1.0, 'note': 'x'}

    def test_grid_has_low_point_f0_2f0_and_reaches_f_max(self):
        import ds_handoff
        freqs = ds_handoff.em_hint_frequencies(self.HINT)
        self.assertEqual(freqs[0], 1e8)
        self.assertLessEqual(freqs[0], 0.2e9)
        self.assertIn(round(4.28e9), freqs)
        self.assertIn(round(8.56e9), freqs)
        self.assertGreaterEqual(freqs[-1], 12.84e9)
        self.assertEqual(freqs, sorted(freqs))
        self.assertLessEqual(len(freqs), 40)

    def test_high_f_min_still_gets_a_low_point_and_bad_hint_gives_none(self):
        import ds_handoff
        freqs = ds_handoff.em_hint_frequencies({'f_min_hz': 3e9, 'f_max_hz': 9e9, 'f0_hz': 3e9})
        self.assertEqual(freqs[0], 1e8)
        for bad in (None, {}, {'f_max_hz': 'x'}, {'f_max_hz': float('nan')}, {'f_max_hz': -1}):
            self.assertIsNone(ds_handoff.em_hint_frequencies(bad))

    def test_page_prefills_once_per_handoff_and_keeps_later_edits(self):
        import emx_page

        class Var:
            def __init__(self, value=''):
                self.value = value
            def set(self, value):
                self.value = value
            def get(self):
                return self.value
        page = SimpleNamespace(v={'freq_mode': Var('linear'), 'freq_values': Var('1e9 2e9 3e9')}, discovery_text=Var())
        source = {'ds_handoff': {'id': 'h1', 'em_hint': self.HINT}}
        emx_page.EMXPage._apply_em_hint(page, source)
        self.assertEqual(page.v['freq_mode'].get(), 'list')
        values = [float(x) for x in page.v['freq_values'].get().split()]
        self.assertEqual(values[0], 1e8)
        self.assertGreaterEqual(values[-1], 12.84e9)
        page.v['freq_values'].set('5e9')                      # the user edits; the same hand-off must not overwrite
        emx_page.EMXPage._apply_em_hint(page, source)
        self.assertEqual(page.v['freq_values'].get(), '5e9')
        emx_page.EMXPage._apply_em_hint(page, {'ds_handoff': {'id': 'h2', 'em_hint': self.HINT}})   # a new hand-off does
        self.assertNotEqual(page.v['freq_values'].get(), '5e9')
        emx_page.EMXPage._apply_em_hint(page, {})              # no hint: nothing changes


class NoForcedDigestReplay(unittest.TestCase):
    GIVEN = {'model': 'differential_inductor', 'parameters': {'width': '7.5', 'turns': 3},
             'layers': {'body': 'M9', 'lead': 'M7'}}

    def setUp(self):
        import flux_api
        self.flux_api = flux_api
        design = flux_api.normalize(dict(self.GIVEN, parameters={'width': 7.5, 'turns': 3}))
        design['layers'] = {'body': 'M9', 'crossing': 'M8', 'pgs': 'M1', 'ring': 'AP', 'ground_route': 'M2'}
        self.base = dict(design, library='L', cell='F_x')

    def test_record_gives_given_canonical_and_digest_only(self):
        import ds_handoff
        moved = dict(self.base, parameters=dict(self.base['parameters'], width=10))
        out = ds_handoff.record({'id': 'u', 'em_hint': {}}, self.base, moved, given_layers=self.GIVEN['layers'],
                                given_parameters=self.GIVEN['parameters'], imported_model=self.GIVEN['model'],
                                given_leg_pins={'L1': [{'name': 'PA'}]})
        for removed in ('params_filled', 'layers_filled', 'leg_pins_filled'):
            self.assertNotIn(removed, out)
        self.assertEqual(out['given'], {'model': 'differential_inductor', 'parameters': self.GIVEN['parameters'],
                                        'layers': self.GIVEN['layers'], 'leg_pins': {'L1': [{'name': 'PA'}]}})
        self.assertEqual(out['canonical'], self.flux_api.canonical_design(moved))
        self.assertEqual(out['flux_design_sha256'], self.flux_api.design_digest(moved))
        self.assertEqual((out['modified'], out['changed_keys']), (True, ['width']))
        self.assertEqual(out['id'], 'u')                    # the client's own fields pass through
        self.assertNotIn('given', ds_handoff.record({'id': 'u'}, self.base, self.base))

    def test_unreproducible_values_no_longer_raise(self):
        import ds_handoff
        # a given value that is not a number, a design of another model: the old replay self-check raised here
        final = dict(self.base, parameters=dict(self.base['parameters']))
        out = ds_handoff.record({'id': 'u'}, final, final, given_layers={}, given_parameters={'width': 'oops'})
        self.assertEqual(out['given']['parameters'], {'width': 'oops'})
        self.assertTrue(out['flux_design_sha256'])
        self.assertFalse(hasattr(ds_handoff, 'replay_overlays'))

    def test_changed_keys_failure_never_fails_the_record(self):
        import ds_handoff
        with patch.object(ds_handoff, 'changed_keys', side_effect=KeyError('boom')):
            out = ds_handoff.record({'id': 'u'}, self.base, self.base)
        self.assertIsNone(out['changed_keys'])
        self.assertIsNone(out['modified'])
        self.assertIn('boom', out['changed_keys_error'])
        self.assertTrue(out['flux_design_sha256'])

    def test_undigestible_design_still_records(self):
        import ds_handoff
        bad = dict(self.base, parameters={'width': float('nan')})
        out = ds_handoff.record({'id': 'u'}, self.base, bad)
        self.assertIsNone(out['canonical'])
        self.assertIsNone(out['flux_design_sha256'])
        self.assertIn('flux_design_sha256_error', out)

    def test_gui_helpers_and_default_layers_are_kept(self):
        import backend
        for name in ('preferred_layer', 'switch_value', 'draft_layers', 'complete_layers', 'derive_tap_layer'):
            self.assertTrue(callable(getattr(backend, name)), name)
        self.assertTrue(callable(self.flux_api.default_layers))
        import ds_handoff
        self.assertTrue(callable(ds_handoff.layers_overlay))
        self.assertTrue(callable(ds_handoff.baseline_design))

    def test_import_report_has_given_and_canonical(self):
        import ds_handoff
        given = {'model': 'differential_inductor', 'parameters': {'width': 7.5, 'bogus': 1}, 'layers': {'body': 'M9'}}
        schema = {f['name'] for f in self.flux_api._models()['differential_inductor']['parameter_schema']}
        report = ds_handoff.import_report(given, schema, {'body', 'crossing'}, self.base, self.base)
        self.assertEqual(report['given'], given)
        self.assertEqual(report['canonical'], self.flux_api.canonical_design(self.base))
        self.assertEqual(report['flux_design_sha256'], self.flux_api.design_digest(self.base))
        self.assertIn('bogus', report['dropped'])
        for removed in ('params_filled', 'layers_filled', 'leg_pins_filled'):
            self.assertNotIn(removed, report)


class HandoffWithoutLibraryShowsParametersFirst(unittest.TestCase):
    def test_parameters_are_shown_then_what_is_missing_is_named(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import json
        import test_ds_presim as presim
        controller = presim.HandoffImportTests().controller()
        controller.context = None
        controller.library = None
        controller.vars['width'].set(1.0)
        with tempfile.TemporaryDirectory(prefix='flux-handoff-') as tmp:
            path = Path(tmp) / 'h.json'
            path.write_text(json.dumps(presim._handoff(parameters={'width': 7.5, 'turns': 3, 'bogus': 1})))
            self.assertIsNone(controller.load_design_file(str(path)))
            self.assertEqual(controller.pending_design, str(path))      # still applied once a library is bound
            self.assertEqual(controller.vars['width'].get(), 7.5)        # the parameters are on screen first
            self.assertEqual(controller.vars['turns'].get(), 3)
            self.assertEqual(sorted(controller.waiting_design_shown)[:2], ['turns', 'width'])
            text = controller.status.get()
            self.assertIn('2 parameter(s)', text)
            self.assertIn('design library', text)
            self.assertIn('PDK technology', text)
            self.assertNotIn('failed', text.lower())

    def test_library_without_pdk_names_only_the_technology(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import json
        import test_ds_presim as presim
        controller = presim.HandoffImportTests().controller()
        controller.library = {'name': 'L', 'available': False}
        with tempfile.TemporaryDirectory(prefix='flux-handoff-') as tmp:
            path = Path(tmp) / 'h.json'
            path.write_text(json.dumps(presim._handoff()))
            controller.load_design_file(str(path))
            text = controller.status.get()
            self.assertIn('PDK technology', text)
            self.assertNotIn('design library (Load library)', text)


class ExportGdsUsesTheSharedDiscovery(unittest.TestCase):
    def test_export_gds_has_no_fixed_config_and_calls_discover_config_plain(self):
        text = (Path(__file__).resolve().parents[1] / 'passive_top.py').read_text()
        self.assertNotIn('/opt/' + 'eda', text)
        import re
        call = re.search(r"emx_adapter\.discover_config\(entry\['technology'\], source_context\['runtime'\][^\n]*\n", text)
        self.assertIsNotNone(call)
        self.assertNotIn('config_file', call.group(0))
