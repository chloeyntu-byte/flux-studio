"""Workspace-library binding: cds.lib parsing, the file-dialog based library dialog, TFGEN_LIBRARY, technology lock."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import workspace_library as wl


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='flux-wslib-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()

    def lib(self, relative):
        path = self.base / relative
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write(self, relative, text):
        path = self.base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path


class ParseCdsLib(Base):
    """``parse_cds_lib`` is ``edautil.cdslib.read`` with its default semantics, which are what Virtuoso IC 6.1.8 does:
    (1) a relative path in a symlinked cds.lib is relative to the directory of the link, not of its target;
    (2) a word that starts with ``--`` is a comment wherever it stands, ``--lib`` is not a path;
    (3) a single quote is an ordinary character, only double quotes group."""

    def test_quotes_relative_paths_and_define_order(self):
        self.lib('ws/DesignA')
        cds = self.write('ws/cds.lib', 'DEFINE "DesignA" "DesignA"\nDEFINE "My Lib" "with space/lib"\nDEFINE DesignA other/A2\n')
        libs, warnings = wl.parse_cds_lib(cds)
        self.assertEqual(list(libs), ['DesignA', 'My Lib'])
        self.assertEqual(libs['DesignA'], self.base / 'ws/other/A2')       # a later DEFINE wins
        self.assertEqual(libs['My Lib'], self.base / 'ws/with space/lib')
        # Virtuoso warns about the redefinition and about directories that do not exist; nothing else
        self.assertTrue(all('redefines' in w or 'does not exist' in w for w in warnings), warnings)
        self.assertTrue(any('redefines' in w for w in warnings))

    def test_single_quotes_are_ordinary_characters(self):
        # Virtuoso IC618: 'x' is a path with the quote characters, not a quoted word
        cds = self.write('ws/cds.lib', "DEFINE Sq './sq'\n")
        libs, _ = wl.parse_cds_lib(cds)
        self.assertEqual(libs['Sq'], self.base / "ws/'./sq'")

    def test_unreadable_or_missing_include_only_warns(self):
        # a PDK mapping the user cannot read must not block choosing a library
        self.write('ws/bad.lib', 'DEFINE Hidden hidden\n')
        cds = self.write('ws/cds.lib', 'DEFINE Own own\nINCLUDE bad.lib\nINCLUDE nope.lib\nDEFINE After after\n')
        real = open
        bad = str(self.base / 'ws/bad.lib')

        def deny(path, *args, **kwargs):
            if os.path.realpath(str(path)) == os.path.realpath(bad):
                raise PermissionError(13, 'Permission denied', str(path))
            return real(path, *args, **kwargs)
        with patch('builtins.open', deny):            # root reads 0000 files, so the denial is injected at open()
            libs, warnings = wl.parse_cds_lib(cds)
            choices, choice_warnings = wl.library_choices(cds)
        self.assertEqual([c['name'] for c in choices], ['Own', 'After'])
        self.assertTrue(choice_warnings)
        self.assertEqual(list(libs), ['Own', 'After'])
        self.assertTrue(any('bad.lib' in w and 'cannot be read' in w for w in warnings), warnings)
        self.assertTrue(any('nope.lib' in w for w in warnings), warnings)
        # the same with a real 0000 file (not for root)
        if os.geteuid() != 0:
            (self.base / 'ws/bad.lib').chmod(0)
            libs, warnings = wl.parse_cds_lib(cds)
            self.assertEqual(list(libs), ['Own', 'After'])
            self.assertTrue(any('bad.lib' in w for w in warnings))

    def test_include_and_softinclude_resolve_against_the_including_file(self):
        self.write('shared/inc/base.lib', 'DEFINE Shared ../libs/Shared\nINCLUDE nested.lib\n')
        self.write('shared/inc/nested.lib', 'DEFINE Nested nestedlib\n')
        cds = self.write('ws/cds.lib', 'INCLUDE ../shared/inc/base.lib\nSOFTINCLUDE missing.lib\nSOFTINCLUDE "../shared/inc/nested.lib"\nDEFINE Own own\n')
        libs, _ = wl.parse_cds_lib(cds)
        self.assertEqual(libs['Shared'], self.base / 'shared/libs/Shared')       # sub/../x is reported as x (normpath)
        self.assertEqual(libs['Nested'], self.base / 'shared/inc/nestedlib')
        self.assertEqual(libs['Own'], self.base / 'ws/own')

    def test_missing_include_is_a_warning_and_cycles_terminate(self):
        cds = self.write('ws/cds.lib', 'INCLUDE nope.lib\nDEFINE Own own\n')
        libs, warnings = wl.parse_cds_lib(cds)
        self.assertEqual(sorted(libs), ['Own'])
        self.assertTrue(any('nope.lib' in w for w in warnings))
        a = self.write('c/a.lib', 'DEFINE A a\nINCLUDE b.lib\n')
        self.write('c/b.lib', 'DEFINE B b\nINCLUDE a.lib\n')
        libs, _ = wl.parse_cds_lib(a)
        self.assertEqual(sorted(libs), ['A', 'B'])
        with self.assertRaises(ValueError):
            wl.parse_cds_lib(self.base / 'absent.lib')

    def test_undefine_removes_an_earlier_or_included_library(self):
        self.write('ws/inc.lib', 'DEFINE Gone gone\nDEFINE Kept kept\n')
        cds = self.write('ws/cds.lib', 'INCLUDE inc.lib\nUNDEFINE Gone\nDEFINE Other other\nUNDEFINE Missing\n')
        libs, _ = wl.parse_cds_lib(cds)
        self.assertEqual(list(libs), ['Kept', 'Other'])

    def test_softdefine_only_when_the_directory_exists(self):
        self.lib('ws/real')
        cds = self.write('ws/cds.lib', 'SOFTDEFINE Real real\nSOFTDEFINE Ghost ghost\n')
        libs, _ = wl.parse_cds_lib(cds)
        self.assertEqual(list(libs), ['Real'])

    def test_comments_only_as_separate_words(self):
        cds = self.write('ws/cds.lib', '# whole line\n-- whole line\nDEFINE A ./#models   # trailing\n'
                         'DEFINE B --lib -- trailing\nDEFINE C lib#1 # x\nDEFINE D "quoted # path" # y\n'
                         'DEFINE E a--b\nUNDEFINE Nope --\n')
        libs, warnings = wl.parse_cds_lib(cds)
        self.assertEqual(libs['A'], self.base / 'ws/#models')
        self.assertNotIn('B', libs)                    # IC618: a word that starts with -- is a comment, so B is incomplete
        self.assertEqual(libs['C'], self.base / 'ws/lib#1')
        self.assertEqual(libs['D'], self.base / 'ws/quoted # path')
        self.assertEqual(libs['E'], self.base / 'ws/a--b')
        self.assertTrue(all('does not exist' in w or 'incomplete' in w for w in warnings), warnings)

    def test_symlinked_cds_lib_uses_the_directory_of_the_link(self):
        # IC618: relative paths are relative to the directory of the link, not of the
        # real file; an INCLUDEd file's own lines are relative to that file's directory
        self.write('real/cds.lib', 'DEFINE Linked mylib\nINCLUDE side.lib\n')
        self.write('real/side.lib', 'DEFINE Side sidelib\n')
        self.write('ws/side.lib', 'DEFINE Near nearlib\n')
        link = self.base / 'ws' / 'cds.lib'
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(self.base / 'real/cds.lib')
        libs, _ = wl.parse_cds_lib(link)
        self.assertEqual(libs['Linked'], self.base / 'ws/mylib')
        self.assertEqual(libs['Near'], self.base / 'ws/nearlib')       # INCLUDE side.lib found beside the link
        self.assertNotIn('Side', libs)

    def test_environment_variables_unknown_and_incomplete_lines_warn(self):
        with patch.dict(os.environ, {'FLUX_T_ROOT': str(self.base / 'x')}):
            cds = self.write('ws/cds.lib', 'DEFINE V $FLUX_T_ROOT/v\nDEFINE W ${FLUX_T_ROOT}/w\nASSIGN V y\nBOGUS 1 2\nDEFINE Short\nDEFINE "open x\n')
            libs, warnings = wl.parse_cds_lib(cds)
        self.assertEqual((libs['V'], libs['W']), (self.base / 'x/v', self.base / 'x/w'))
        self.assertEqual(len([w for w in warnings if 'does not exist' not in w]), 3)     # unknown, incomplete, unparsable

    def test_resolve_selection_file_folder_and_parent(self):
        cds = self.write('ws/cds.lib', 'DEFINE A a\n')
        self.lib('ws/sub/deeper')
        self.assertEqual(wl.resolve_selection(str(cds)), (self.base / 'ws', cds))
        self.assertEqual(wl.resolve_selection(str(self.base / 'ws')), (self.base / 'ws', self.base / 'ws/cds.lib'))
        self.assertEqual(wl.resolve_selection(str(self.base / 'ws/sub/deeper'))[1], self.base / 'ws/cds.lib')
        self.write('ws/other.lib', 'DEFINE B b\n')
        self.assertEqual(wl.resolve_selection(str(self.base / 'ws/other.lib'))[1], self.base / 'ws/other.lib')
        with self.assertRaises(ValueError):
            wl.resolve_selection(str(self.base / 'nowhere'))
        with self.assertRaises(ValueError):
            wl.resolve_selection('')
        empty = self.lib('empty')
        with patch.object(Path, 'parents', create=True):
            pass
        # a folder with no cds.lib anywhere above it (outside the temp tree's own cds.lib)
        self.assertRaises(ValueError, wl.resolve_selection, '/proc/self/fdinfo' if not (Path('/cds.lib').exists()) else str(empty))


class EnvironmentBinding(Base):
    def setUp(self):
        Base.setUp(self)
        self.write('ws/cds.lib', 'DEFINE LibOne one\nDEFINE LibTwo two\n')

    def test_none_without_the_variable(self):
        self.assertIsNone(wl.environment_binding({}))
        self.assertIsNone(wl.environment_binding({'TFGEN_LIBRARY': '  '}))

    def test_workspace_and_cds_lib_variants(self):
        got = wl.environment_binding({'TFGEN_LIBRARY': 'LibTwo', 'TFGEN_WORKSPACE': str(self.base / 'ws')})
        self.assertEqual((got['library'], got['workspace'], got['cds_lib']),
                         ('LibTwo', str(self.base / 'ws'), str(self.base / 'ws/cds.lib')))
        self.write('elsewhere/my.lib', 'DEFINE Special s\n')
        got = wl.environment_binding({'TFGEN_LIBRARY': 'Special', 'TFGEN_WORKSPACE': str(self.base / 'ws'),
                                      'TFGEN_CDS_LIB': '../elsewhere/my.lib'})
        self.assertEqual(got['cds_lib'], str(self.base / 'elsewhere/my.lib'))
        got = wl.environment_binding({'TFGEN_LIBRARY': 'LibOne'}, default_workspace=self.base / 'ws')
        self.assertEqual(got['libraries'], ['LibOne', 'LibTwo'])

    def test_unknown_library_lists_what_exists(self):
        with self.assertRaises(wl.LibraryNotFound) as raised:
            wl.environment_binding({'TFGEN_LIBRARY': 'Nope', 'TFGEN_WORKSPACE': str(self.base / 'ws')})
        self.assertEqual(raised.exception.available, ['LibOne', 'LibTwo'])
        self.assertIn('TFGEN_LIBRARY=Nope', str(raised.exception))
        with self.assertRaises(ValueError):
            wl.environment_binding({'TFGEN_LIBRARY': 'LibOne'})          # nothing says where


class Describe(unittest.TestCase):
    def test_metal_groups(self):
        layers = [dict(name=n, order=i) for i, n in enumerate(['M1', 'M2', 'M3', 'M4', 'M5', 'M6', 'M7', 'M8', 'M9', 'AP'])]
        self.assertEqual(wl.metal_groups(layers), 'M1-M9 (9), AP')
        gap = [dict(name='M1', order=0), dict(name='M2', order=1), dict(name='M4', order=2), dict(name='TM1', order=3), dict(name='TM2', order=4)]
        self.assertEqual(wl.metal_groups(gap), 'M1-M2 (2), M4, TM1-TM2 (2)')
        self.assertEqual(wl.metal_groups([]), 'none')

    def test_conflict_warnings(self):
        found = wl.conflict_warnings({'body': 'M12', 'pgs': 'M1', 'zz': 'X'}, {'body': 'M9', 'pgs': 'M1'}, {'body', 'pgs'}, 'fab65', 'Lib')
        self.assertEqual([(w['role'], w['given'], w['used']) for w in found], [('body', 'M12', 'M9')])
        self.assertIn('M12', found[0]['message'])
        self.assertIn('M9', found[0]['message'])


# --------------------------------------------------------------------------------------------- real Tk
try:
    import tkinter as tk
    from tkinter import ttk
    _DISPLAY = bool(os.environ.get('DISPLAY'))
except ImportError:                                                    # pragma: no cover
    _DISPLAY = False


def _tech():
    return json.loads((HERE / 'fixtures' / 'generic_a.json').read_text())


def _entry(name, workspace, cds_lib, layers=None):
    import backend
    tech = _tech()
    if layers:
        tech = dict(tech, layers=layers)
    return dict(name=name, available=True, technology=tech['technology'], workspace=str(workspace), cds_lib=str(cds_lib),
                layers=tech['layers'],
                model_default_layers={m['id']: backend.layer_defaults(tech, m['id']) for m in backend.models()},
                default_layers=backend.layer_defaults(tech))


@unittest.skipUnless(_DISPLAY, 'needs a Tk display')
class LibraryDialog(Base):
    def setUp(self):
        Base.setUp(self)
        import app
        import backend
        self.app, self.backend = app, backend
        self.lib('ws/DesignA')
        self.lib('ws/DesignB')
        self.cds = self.write('ws/cds.lib', 'DEFINE DesignA DesignA\nDEFINE "DesignB" "DesignB"\nDEFINE Gone gone\n')
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.close)
        patcher = patch.object(backend, 'load_context', side_effect=ValueError('no native in this test'))
        patcher.start()
        self.addCleanup(patcher.stop)
        # the dialog would find the host's own cds.lib next to the Flux folder by itself: none in these tests
        found = patch.object(wl, 'discover_mapping', return_value=None)
        found.start()
        self.addCleanup(found.stop)
        # nor the workspaces of this account and its open editors
        env = patch.dict(os.environ, {'FLUX_SITE_SEARCH': 'no', 'XDG_CONFIG_HOME': str(self.base / 'config')}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for key in ('TFGEN_LIBRARY', 'TFGEN_WORKSPACE', 'TFGEN_CDS_LIB'):
            os.environ.pop(key, None)
        self.ui = app.TransformerApp(self.root)
        self.pump()

    def close(self):
        try:
            self.ui.destroy()
        except Exception:                                              # noqa: BLE001
            pass
        try:
            self.root.destroy()
        except Exception:                                              # noqa: BLE001
            pass

    def pump(self, n=30):
        for _ in range(n):
            self.root.update()
            time.sleep(0.01)

    def test_file_dialog_fills_the_library_list_and_load_binds_it(self):
        ui = self.ui
        ui.custom_library()
        with patch.object(self.app.filedialog, 'askopenfilename', return_value=str(self.cds)) as ask:
            ui.browse_workspace_library('file')
        self.assertTrue(ask.called)
        state = ui.library_dialog
        self.assertEqual(list(state['combo'].cget('values')), ['DesignA', 'DesignB', 'Gone'])
        self.assertEqual(state['path'].get(), str(self.cds))
        self.assertEqual(str(state['load'].cget('state')), 'disabled')
        state['choice'].set('DesignB')
        ui._dialog_library_selected()
        self.assertEqual(str(state['load'].cget('state')), 'normal')
        self.assertIn(str(self.base / 'ws/DesignB'), state['detail'].get())
        calls = []
        with patch.object(ui, 'submit', side_effect=lambda *a: calls.append(a)):
            ui._dialog_load()
        self.assertEqual(calls, [('library', 'DesignB', str(self.base / 'ws'), str(self.cds))])
        self.assertIsNone(ui.library_dialog)                           # the dialog closed
        self.assertEqual(ui.bound_request[0], 'DesignB')

    def test_folder_dialog_finds_cds_lib_and_a_missing_library_directory_cannot_load(self):
        ui = self.ui
        ui.custom_library()
        with patch.object(self.app.filedialog, 'askdirectory', return_value=str(self.base / 'ws')):
            ui.browse_workspace_library('folder')
        state = ui.library_dialog
        self.assertEqual(state['cds_lib'], str(self.cds))
        state['choice'].set('Gone')
        ui._dialog_library_selected()
        self.assertEqual(str(state['load'].cget('state')), 'disabled')
        self.assertIn('missing', state['detail'].get())
        with patch.object(self.app.filedialog, 'askdirectory', return_value=str(self.lib('nolib_parent_free'))):
            with patch.object(wl, 'resolve_selection', side_effect=ValueError('No cds.lib found')):
                ui.browse_workspace_library('folder')
        self.assertIn('No cds.lib', state['detail'].get())
        self.assertEqual(list(state['combo'].cget('values')), [])

    def test_cancelled_file_dialog_changes_nothing(self):
        ui = self.ui
        ui.custom_library()
        with patch.object(self.app.filedialog, 'askopenfilename', return_value=''):
            self.assertIsNone(ui.browse_workspace_library('file'))
        self.assertEqual(list(ui.library_dialog['combo'].cget('values')), [])

    def test_advanced_typed_fields_remain(self):
        ui = self.ui
        ui.custom_library()
        state = ui.library_dialog
        state['advanced_open'].set(True)
        state['name'].set('DesignA')
        state['typed_workspace'].set(str(self.base / 'ws'))
        state['mapping'].set('')
        calls = []
        with patch.object(ui, 'submit', side_effect=lambda *a: calls.append(a)):
            state['typed_load']()
        self.assertEqual(calls, [('library', 'DesignA', str(self.base / 'ws'), str(self.cds))])

    def test_loaded_library_shows_technology_metal_groups_and_locks(self):
        ui = self.ui
        entry = _entry('DesignA', self.base / 'ws', self.cds)
        ui.bound_request = ('DesignA', str(self.base / 'ws'), str(self.cds))
        ui._result(0, 'library', ui.revision, True, entry)
        self.pump()
        info = ui.library_info.get()
        self.assertIn('Workspace library DesignA (locked)', info)
        self.assertIn(_tech()['technology'], info)
        self.assertIn('M1-M9 (9), AP', info)
        self.assertEqual(ui.bound_library, 'DesignA')
        self.assertEqual(list(ui.library_combo.cget('values')), ['DesignA'])
        self.assertEqual(str(ui.library_combo.cget('state')), 'disabled')

    def test_env_library_loads_without_a_dialog(self):
        ui = self.ui
        entry = _entry('DesignB', self.base / 'ws', self.cds)
        seen = []

        def register(name, workspace, cds_lib=None):
            seen.append((name, workspace, cds_lib))
            return dict(entry, libraries=[entry])
        env = {'TFGEN_LIBRARY': 'DesignB', 'TFGEN_WORKSPACE': str(self.base / 'ws')}
        with patch.dict(os.environ, env), patch.object(self.backend, 'register_library', side_effect=register), \
                patch.object(self.app.messagebox, 'showerror') as error:
            ui.startup_library()
            for _ in range(100):
                self.root.update()
                time.sleep(0.01)
                if ui.bound_library:
                    break
        self.assertEqual(seen, [('DesignB', str(self.base / 'ws'), str(self.cds))])
        self.assertEqual(ui.bound_library, 'DesignB')
        self.assertEqual(ui.vars['library'].get(), 'DesignB')
        self.assertIsNone(ui.library_dialog)
        self.assertFalse(error.called)

    def _plain_start(self, recent=()):
        """startup_library in the workspace folder: (submitted jobs, dialog state)."""
        env = {k: v for k, v in os.environ.items() if not k.startswith('TFGEN_')}
        env['TFGEN_LAUNCH_CWD'] = str(self.base / 'ws')
        with patch.dict(os.environ, env, clear=True), patch.object(self.app.site_detect, 'recent', return_value=list(recent)), \
                patch.object(self.ui, 'submit') as submit, \
                patch.object(self.backend, 'load_context', side_effect=AssertionError('opened every library')):
            self.ui.startup_library()
            self.pump(5)
        return [call[0] for call in submit.call_args_list if call[0][0] in ('context', 'library')], self.ui.library_dialog

    def test_plain_start_lists_the_libraries_and_opens_none(self):
        jobs, state = self._plain_start()
        self.assertEqual(jobs, [])
        self.assertEqual(list(state['combo'].cget('values')), ['DesignA', 'DesignB', 'Gone'])
        self.assertIn('1 of them missing', state['detail'].get())
        self.assertEqual(list(self.ui.library_combo.cget('values')), ['DesignA', 'DesignB'])       # the page offers them too
        state['dialog'].destroy()
        self.ui.vars['library'].set('DesignB')
        with patch.object(self.ui, 'submit') as submit:
            self.ui._library_changed()
        self.assertEqual(submit.call_args[0], ('library', 'DesignB', str(self.base / 'ws'), str(self.cds)))

    def test_plain_start_loads_only_the_library_used_last(self):
        jobs, state = self._plain_start([dict(workspace=str(self.base / 'ws'), cds_lib=str(self.cds), library='DesignB')])
        self.assertEqual(jobs, [('library', 'DesignB', str(self.base / 'ws'), str(self.cds))])
        self.assertIsNone(state)

    def test_a_folder_that_does_not_answer_counts_as_missing(self):
        real = wl._is_dir
        with patch.object(wl, '_is_dir', side_effect=lambda path: time.sleep(1.5) if 'dead' in path else real(path)):
            start = time.monotonic()
            found = wl.folder_access([str(self.base), '/dead/mount'], limit=.2)
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(found, {str(self.base): (True, True, True), '/dead/mount': (False, False, False)})

    def test_env_library_not_in_cds_lib_reports_and_falls_back_to_the_dialog(self):
        ui = self.ui
        env = {'TFGEN_LIBRARY': 'NoSuchLib', 'TFGEN_CDS_LIB': str(self.cds), 'TFGEN_WORKSPACE': str(self.base / 'ws')}
        with patch.dict(os.environ, env), patch.object(self.app.messagebox, 'showerror') as error, \
                patch.object(ui, 'submit') as submit:
            ui.startup_library()
            self.pump(5)
            state = ui.library_dialog
        self.assertFalse(submit.called)
        self.assertTrue(error.called)
        message = error.call_args[0][1]
        self.assertIn('NoSuchLib', message)
        self.assertIn('DesignA', message)
        self.assertIn('NoSuchLib', ui.status.get())
        self.assertIsNotNone(state)                                   # the dialog is open, list read from the cds.lib
        self.assertEqual(list(state['combo'].cget('values')), ['DesignA', 'DesignB', 'Gone'])

    def test_handoff_layers_conflicting_with_the_bound_technology_warn_and_follow_the_library(self):
        ui = self.ui
        tech = _tech()
        layers = [layer for layer in tech['layers'] if layer['name'] not in ('M9', 'AP')]      # a smaller stack
        entry = _entry('DesignA', self.base / 'ws', self.cds, layers=layers)
        ui.bound_request = ('DesignA', str(self.base / 'ws'), str(self.cds))
        ui.live_preview.set(False)                                    # the fixture library cannot be drawn
        ui._result(0, 'library', ui.revision, True, entry)
        self.pump()
        handoff = dict(schema='ds.flux_handoff.v1', ds_handoff={'id': 'conflict'},
                       design=dict(model='differential_inductor', library='OtherLib', cell='dut',
                                   parameters={}, layers={'body': 'M9', 'crossing': 'M5'}))
        path = self.base / 'handoff.json'
        path.write_text(json.dumps(handoff))
        report = ui.load_design_file(str(path))
        self.pump()
        self.assertIsNotNone(report, ui.status.get())
        warnings = {(w['code'], w['role']): w for w in report['warnings']}
        body = warnings[('layer_conflict_workspace_tech', 'body')]
        self.assertEqual(body['given'], 'M9')
        self.assertIn(body['used'], [layer['name'] for layer in layers])
        self.assertEqual(ui.vars['body'].get(), body['used'])
        self.assertEqual(body['library'], 'DesignA')
        self.assertNotIn(('layer_conflict_workspace_tech', 'crossing'), warnings)              # M5 exists: kept
        self.assertIn(('library_conflict_workspace', None), warnings)
        self.assertEqual(report['coerced']['layers.body'][0], 'M9')                           # existing field still there
        self.assertIn('Warning: Layer role body', ui.status.get())
        self.assertEqual(ui.kept_status, ui.status.get())             # still shown after the automatic check
        shown = [ui.error_tree.item(i, 'values')[1] for i in ui.error_tree.get_children()]
        self.assertTrue(any('Layer role body' in text for text in shown))

    def test_handoff_without_conflict_or_without_a_bound_library_adds_no_warnings(self):
        ui = self.ui
        entry = _entry('DesignA', self.base / 'ws', self.cds)
        ui.bound_request = ('DesignA', str(self.base / 'ws'), str(self.cds))
        ui._result(0, 'library', ui.revision, True, entry)
        self.pump()
        handoff = dict(schema='ds.flux_handoff.v1', design=dict(model='differential_inductor', library='DesignA',
                                                               cell='dut', parameters={}, layers={'body': 'M9'}))
        report = ui.apply_design(handoff)                            # bound, nothing conflicts
        self.assertNotIn('warnings', report)
        self.assertEqual(ui.workspace_warnings, [])
        ui.bound_library = None
        handoff['design']['layers'] = {'body': 'M99'}
        with self.assertRaises(ValueError):                          # unbound: a metal the PDK lacks is refused as before
            ui.apply_design(handoff)


if __name__ == '__main__':
    unittest.main()


class MappingDiscovery(unittest.TestCase):
    """cds.lib / cds.lib.<x> / cds_<x>.lib, found next to Flux by itself; unreadable includes do not block."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_names_and_order(self):
        for name in ('cds_abc.lib', 'cds.lib.abc', 'cds.lib.bak-1', 'other.lib'):
            (self.base / name).write_text('DEFINE A a\n')
        self.assertEqual([p.name for p in wl.mapping_files(self.base)], ['cds.lib.abc', 'cds_abc.lib'])
        (self.base / 'cds.lib').write_text('DEFINE A a\n')
        self.assertEqual(wl.mapping_files(self.base)[0].name, 'cds.lib')
        self.assertEqual(wl.resolve_selection(self.base)[1].name, 'cds.lib')

    def test_discovery_prefers_the_folder_holding_flux(self):
        flux = self.base / 'flux'
        flux.mkdir()
        (self.base / 'cds_abc.lib').write_text('DEFINE A a\n')
        found = wl.discover_mapping(wl.default_search_folders(flux)[:2])
        self.assertEqual(found, self.base / 'cds_abc.lib')
        self.assertIsNone(wl.discover_mapping([flux]))

    @unittest.skipIf(os.geteuid() == 0, 'root reads every file')
    def test_unreadable_include_is_skipped(self):
        other = self.base / 'other.lib'
        other.write_text('DEFINE Theirs theirs\n')
        other.chmod(0)
        cds = self.base / 'cds.lib'
        cds.write_text('INCLUDE other.lib\nDEFINE Mine mine\n')
        libs, warnings = wl.parse_cds_lib(cds)
        self.assertEqual(sorted(libs), ['Mine'])
        self.assertTrue(warnings)
