"""The Passive_TOP page, Export… and Packs… (passive_top_page, flux_export, tool_windows).

Runs use a stand-in for ``flux_cli.py flow`` unless stated; ``test_a_real_check`` runs the real one without a library.
"""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
import tkinter as tk
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
import flux_cli
import flux_export
import flux_flow
import passive_top_page as page_module
import test_interface_v1 as ti
import tool_windows
import ui_kit

LIBRARY = dict(name='LIB', available=True, workspace='/ws', cds_lib='/ws/cds.lib')


def pump(widget, until, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        widget.update()
        if until():
            return True
        time.sleep(.01)
    return False


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='flux-page-'))
        self.addCleanup(shutil.rmtree, str(self.dir), True)

    def interface(self, **passive):
        data = ti.interface()
        data['passive'].update(em_spec=dict(f_min_hz=5e8, f0_hz=1e9, f_max_hz=2e9, harmonics=3), **passive)
        path = self.dir / 'interface.json'
        path.write_text(json.dumps(data))
        return path

    def run_folder(self, solved=True):
        """The files of a finished flow run."""
        run = self.dir / 'run'
        (run / 'emx').mkdir(parents=True)
        artifacts = dict(gds='layout.gds', assembly='assembly.json', passive_cell=dict(library='LIB', cell='COIL', view='layout'))
        artifacts.update(dict(interface='emx/interface.flux.json', snp='emx/r.s2p') if solved else dict(interface='interface.flux-geometry.json'))
        for name in [v for v in artifacts.values() if isinstance(v, str)] + (['emx/nport.json'] if solved else []):
            (run / name).write_text('content of ' + name)
        (run / 'flow.json').write_text(json.dumps(dict(schema='flux.flow.result.v1', ok=True, em_status='fresh' if solved else 'not_solved', artifacts=artifacts)))
        return run


class ProfileTests(Folder):
    def test_a_profile_for_each_task(self):
        spec = dict(f_min_hz=1e9, f0_hz=2e9, f_max_hz=3e9)
        check = page_module.flow_profile('/i.json', '/out', 'check', LIBRARY, '/t.json')
        draw = page_module.flow_profile('/i.json', '/out', 'draw', LIBRARY)
        solve = page_module.flow_profile('/i.json', '/out', 'solve', LIBRARY, em_spec=spec, files=dict(process_file='/p.proc', layer_map=''))
        self.assertEqual((check['technology'], 'native' in check, check['emx']['mode']), ('/t.json', False, 'none'))
        self.assertEqual(draw['native'], dict(workspace='/ws', library='LIB', cds_lib='/ws/cds.lib'))
        self.assertEqual((draw['emx']['mode'], solve['emx']['mode'], solve['emx']['em_spec']), ('none', 'solve', spec))
        self.assertEqual(solve['emx']['options'], dict(process_file='/p.proc'))
        for profile in (check, draw, solve):
            self.assertEqual(flux_flow.normalize_profile(profile)[1], [])

    def test_an_opened_profile_keeps_what_the_page_does_not_show(self):
        base = dict(interface='/i.json', out_dir='/old', native=dict(workspace='/w', library='L', account='designer'), command_wrapper='lock --',
                    emx=dict(mode='none', em_spec=dict(harmonics=7), capacity=False, options=dict(process_file='/mine.proc')))
        made = page_module.flow_profile('/i.json', '/new', 'solve', None, em_spec=dict(f0_hz=1e9), files=dict(process_file='/other.proc'), base=base)
        self.assertEqual((made['native'], made['command_wrapper'], made['out_dir']), (base['native'], 'lock --', '/new'))
        self.assertEqual((made['emx']['em_spec'], made['emx']['capacity']), (dict(harmonics=7, f0_hz=1e9), False))
        self.assertEqual(made['emx']['options']['process_file'], '/mine.proc')
        self.assertEqual(base['emx']['mode'], 'none')

    def test_a_run_never_reuses_a_folder(self):
        target = self.dir / 'run'
        self.assertEqual(page_module.fresh_folder(target), target)
        target.mkdir()
        self.assertEqual(page_module.fresh_folder(target), target)
        (target / 'flow.json').write_text('{}')
        self.assertEqual(page_module.fresh_folder(target).name, 'run-2')


class ExportTests(Folder):
    def test_files_of_a_solved_and_a_drawn_run(self):
        run = self.run_folder()
        rows = {row['id']: row for row in flux_export.passive_rows(run)}
        self.assertEqual([name for _s, name in rows['nport']['files']], ['COIL.s2p', 'COIL.nport.json'])
        self.assertEqual([name for _s, name in rows['gds']['files']], ['COIL.gds', 'COIL.report.json'])
        shutil.rmtree(str(run))
        rows = {row['id']: row for row in flux_export.passive_rows(self.run_folder(solved=False))}
        self.assertEqual((rows['interface']['detail'], rows['nport']['files']), ('drawn, not simulated', []))
        self.assertTrue(all(not row['files'] and row['detail'] for row in flux_export.passive_rows(None)))

    def test_a_result_goes_with_its_port_order(self):
        (self.dir / 'c1.s3p').write_text('data')
        row = dict(id='c1', status='completed', snp_path=str(self.dir / 'c1.s3p'), network=dict(snp_port_order=['L1', 'L2', 'CTAP']))
        self.assertIn('not in the results folder', flux_export.candidate_row(row, self.dir)['detail'])
        (self.dir / 'c1-candidate.json').write_text('{}')
        made = flux_export.candidate_row(row, self.dir)
        self.assertEqual([name for _s, name in made['files']], ['c1.s3p', 'c1-candidate.json'])
        self.assertIn('L1 L2 CTAP', made['detail'])
        self.assertFalse(flux_export.candidate_row(dict(row, status='failed'), self.dir)['files'])
        self.assertFalse(flux_export.candidate_row(None, None)['files'])

    def test_export_copies_unchanged_and_names_what_it_replaces(self):
        rows = flux_export.passive_rows(self.run_folder()) + [flux_export.design_row(dict(cell='COIL', model='m'))]
        out = self.dir / 'out'
        self.assertEqual(flux_export.existing(rows, out), [])
        self.assertEqual(len(flux_export.export(rows, out)), 6)
        self.assertEqual((out / 'COIL.gds').read_text(), 'content of layout.gds')
        self.assertEqual(json.loads((out / 'COIL.design.json').read_text())['schema'], 'tfgen.design.v2')
        self.assertEqual(len(flux_export.existing(rows, out)), 6)
        self.assertEqual([p.name for p in out.iterdir() if p.name.startswith('.')], [])
        with self.assertRaisesRegex(ValueError, 'same name'):
            flux_export.export(rows + rows[:1], out)

    def test_every_row_is_in_describe(self):
        """The tools named in the window are those of the hand-over table."""
        table = flux_api.describe()['commands']['gui']['produces']
        named = {tool for row in table for tool in row['to']}
        rows = [flux_export.design_row(dict(cell='C')), flux_export.candidate_row(None, None)] + flux_export.passive_rows(None)
        self.assertLessEqual({tool for row in rows for tool in row['tools']}, named)
        self.assertLessEqual(named, set(tool_windows.TOOL_NAMES))


class WindowCase(Folder):
    def setUp(self):
        Folder.setUp(self)
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.geometry('1100x700')
        ui_kit.apply_theme(self.root)
        self.addCleanup(self.root.destroy)
        for name in ('showerror', 'askyesno'):
            patch = mock.patch('tkinter.messagebox.' + name, return_value=True)
            setattr(self, name, patch.start())
            self.addCleanup(patch.stop)


class PageTests(WindowCase):
    def setUp(self):
        WindowCase.setUp(self)
        self.library, self.bound = dict(LIBRARY), []
        self.page = page_module.PassiveTopPage(self.root, lambda: self.library, lambda: dict(process_file='/p.proc'),
                                               bind=lambda *args: self.bound.append(args))
        self.page.pack(fill='both', expand=True)
        patch = mock.patch.object(self.page, '_technology', return_value=ti.TECH)
        patch.start()
        self.addCleanup(patch.stop)

    def open(self, path=None):
        self.assertTrue(self.page.open_interface(path or self.interface()))
        self.assertTrue(pump(self.root, lambda: not self.page.reading))

    def fake_flow(self, text):
        """A program in place of flux_cli.py that is started the same way."""
        tool = self.dir / 'tool'
        tool.mkdir()
        (tool / 'flux_cli.py').write_text(text)
        patch = mock.patch.object(page_module, 'ROOT', tool)
        patch.start()
        self.addCleanup(patch.stop)

    def test_an_interface_is_shown(self):
        self.assertIn('Open an interface', self.page.block_reason())
        self.open()
        self.assertEqual(len(self.page.magnets.get_children()), len(ti.interface()['passive']['magnets']))
        self.assertTrue(self.page.view.find_withtag('metal'))
        self.assertTrue(self.page.view.find_withtag('pin_name'))
        self.assertEqual(self.page.record_text.get(), 'EM record: none')
        self.assertEqual([v.get() for v in self.page.values.values()], ['0.5', '1', '2'])
        self.assertEqual(self.page.block_reason(), '')
        factor = self.page.view.factor
        self.page.view._wheel(mock.Mock(x=100, y=100), 1.25)
        self.assertGreater(self.page.view.factor, factor)

    def test_what_blocks_a_run(self):
        self.open()
        self.library.update(offline=True)
        self.assertEqual(self.page.block_reason(), '')                       # a check needs no library
        self.page.task.set('draw')
        self.assertIn('Cadence library', self.page.block_reason())
        self.library = None
        self.assertIn('Choose a library', self.page.block_reason())
        self.page.task.set('check')
        self.page._controls()
        self.assertIn('disabled', self.page.start_button.state())

    def test_other_files_are_refused_and_the_open_one_stays(self):
        self.open()
        other = self.dir / 'design.json'
        other.write_text('{"schema": "tfgen.design.v2"}')
        self.assertFalse(self.page.open_interface(other))
        self.assertIn('not an interface file', self.showerror.call_args[0][1])
        self.assertTrue(self.page.interface.endswith('interface.json'))

    def test_a_missing_structure_names_its_pack(self):
        data = ti.interface()
        data['passive']['magnets'][0].pop('design', None)
        data['passive']['magnets'][0].update(structure='spiral_x', params={})
        path = self.dir / 'other.json'
        path.write_text(json.dumps(data))
        self.open(path)
        self.assertIn('Pack spiral_x.passive is not installed', self.page.messages.get('1.0', 'end'))
        self.assertIn('missing pack', str(self.page.magnets.item(self.page.magnets.get_children()[0], 'values')))

    def test_a_profile_fills_the_page(self):
        self.interface()
        profile = dict(schema='flux.flow.profile.v1', interface='interface.json', out_dir='results',
                       native=dict(workspace='ws', library='OTHER'), emx=dict(mode='solve', quick=True, em_spec=dict(f_min_hz=1e9, f0_hz=2e9, f_max_hz=4e9)))
        path = self.dir / 'profile.json'
        path.write_text(json.dumps(profile))
        self.library = None
        self.assertTrue(self.page.open_profile(path))
        self.assertEqual((self.page.task.get(), self.page.quick.get()), ('solve', True))
        self.assertEqual([v.get() for v in self.page.values.values()], ['1', '2', '4'])
        self.assertEqual(self.page.library()['name'], 'OTHER')
        self.assertEqual(self.bound, [('OTHER', str(self.dir.resolve() / 'ws'), str(self.dir.resolve() / 'ws' / 'cds.lib'))])
        self.assertFalse(self.page.is_running)                               # opening starts nothing
        self.assertIn('chosen from the band', self.page.solver_text.get())
        profile['emx']['options'] = dict(frequencies_hz=[0, 1e9, 9e10], process_file='/pdk/a.proc', parallel=4)
        path.write_text(json.dumps(profile))
        self.assertTrue(self.page.open_profile(path))
        self.assertEqual(self.page.solver_text.get(), 'Frequencies: 3 points, 0 to 90 GHz (profile)\nProcess file: a.proc\nparallel 4')
        path.write_text('{"interface": "interface.json"}')
        self.assertFalse(self.page.open_profile(path))
        self.assertIn('out_dir is required', self.showerror.call_args[0][1])

    def test_a_result_becomes_a_coil(self):
        self.open()
        magnet = self.page.data['passive']['magnets'][0]
        import interface_candidate
        base = magnet.get('design') or dict(model=magnet['structure'], parameters=magnet['params'])
        design = json.loads(json.dumps(base))
        design['parameters']['inner_diameter'] += 6
        window = self.page.use_candidate(dict(id='c00007_ab', design=design))
        self.assertIn(magnet['name'], interface_candidate.magnets_for(self.page.data, design))
        window.name.set(magnet['name'])
        window.update()
        self.assertIn('inner_diameter', [key for key, _old, _new in window.changes])
        window.use()
        self.assertTrue(pump(self.root, lambda: not self.page.reading))
        self.assertIn('from result c00007: ', self.page.candidate_text.get())
        self.assertNotEqual(self.page.data, self.page.given)
        written = Path(self.page._run_interface(self.dir))
        self.assertEqual(json.loads(written.read_text()), self.page.data)
        self.page.drop_candidates()
        self.assertEqual((self.page.data, self.page.candidate_text.get()), (self.page.given, ''))
        self.assertEqual(self.page._run_interface(self.dir), self.page.interface)
        self.assertIsNone(self.page.use_candidate(dict(id='c1', design=dict(model='no_such_coil', parameters={}))))
        self.assertIn('no no such coil', self.showerror.call_args[0][1])

    def test_a_cell_that_exists_is_known_before_the_run(self):
        workspace = self.dir / 'ws'
        name = page_module.read_interface(self.interface())
        name = name['passive'].get('cell') or name['top'].get('cell', 'TOP') + '_PASSIVE'
        (workspace / 'LIB' / name).mkdir(parents=True)
        (workspace / 'LIB' / (name + '_2_EM')).mkdir()
        (workspace / 'cds.lib').write_text('DEFINE LIB ./LIB\n')
        self.library.update(workspace=str(workspace), cds_lib=str(workspace / 'cds.lib'))
        self.open()
        self.page.task.set('solve')
        self.assertEqual((self.page.cell.get(), self.page.block_reason()), (name + '_3', ''))
        self.assertEqual(json.loads(Path(self.page._run_interface(workspace)).read_text())['passive']['cell'], name + '_3')
        self.page.cell.set(name + '_2')
        self.assertIn('already in library', self.page.block_reason())
        self.page.task.set('draw')
        self.assertEqual(self.page.block_reason(), '')                       # its EM cell matters to a solve only
        self.page.cell.set(name)
        self.assertIn('already in library', self.page.block_reason())
        self.page.cell.set('a b')
        self.assertIn('letters', self.page.block_reason())
        self.page.task.set('check')
        self.assertEqual(self.page.block_reason(), '')

    def test_a_run_and_its_steps(self):
        self.open()
        self.fake_flow('import json, sys\n'
                       'p = json.load(open(sys.argv[sys.argv.index("--profile") + 1]))\n'
                       'json.dump(dict(state="done", stages=[dict(id="emx", state="done"), dict(id="oa", state="skipped")], warnings=[dict(message="note")]),'
                       ' open(p["out_dir"] + "/status.json", "w"))\n')
        self.page.task.set('solve')
        self.page.output.set(str(self.dir / 'out'))
        self.assertTrue(self.page.start())
        self.assertIn('in progress', self.page.block_reason())
        self.assertTrue(pump(self.root, lambda: not self.page.is_running))
        profile = json.loads((self.dir / 'out' / 'profile.json').read_text())
        self.assertEqual((profile['native']['library'], profile['emx']['options']), ('LIB', dict(process_file='/p.proc')))
        self.assertEqual((self.page.stages.set('emx', 'state'), self.page.stages.set('oa', 'state')), ('done', 'skipped'))
        self.assertIn('Simulated', self.page.status.get())
        self.assertIn('note', self.page.messages.get('1.0', 'end'))

    def test_a_run_that_does_not_come_up_shows_its_last_words(self):
        self.open()
        self.fake_flow('raise SystemExit("no such thing")\n')
        self.page.output.set(str(self.dir / 'out'))
        self.assertTrue(self.page.start())
        self.assertTrue(pump(self.root, lambda: not self.page.is_running))
        self.assertIn('no such thing', self.page.status.get())

    def test_stop_and_close(self):
        self.open()
        self.fake_flow('import signal, sys, time, pathlib\n'
                       'signal.signal(signal.SIGTERM, lambda *a: sys.exit(3))\n'
                       'pathlib.Path("ready").write_text("")\ntime.sleep(60)\n')
        self.page.output.set(str(self.dir / 'out'))
        self.assertTrue(self.page.start())
        self.assertTrue(pump(self.root, (self.dir / 'out' / 'ready').exists))
        closed = []
        self.page.request_close(lambda: closed.append(1))
        self.assertTrue(pump(self.root, lambda: closed))
        self.assertEqual((self.page.is_running, self.page.status.get()), (False, 'Stopped.'))

    def test_the_frequencies_are_checked_first(self):
        self.open()
        self.page.task.set('solve')
        self.page.values['f0_hz'].set('9')
        self.page.output.set(str(self.dir / 'out'))
        self.assertFalse(self.page.start())
        self.assertIn('three frequencies', self.page.status.get())
        self.assertFalse((self.dir / 'out').exists())

    def test_a_real_check(self):
        """The real ``flux_cli.py flow``, without a library."""
        self.open()
        self.page.output.set(str(self.dir / 'out'))
        self.assertTrue(self.page.start())
        self.assertTrue(pump(self.root, lambda: not self.page.is_running, 60))
        self.assertIn('Check passed', self.page.status.get(), self.page.messages.get('1.0', 'end'))
        report = json.loads((self.dir / 'out' / 'assembly.json').read_text())
        self.assertEqual(report['schema'], 'flux.assembly.report.v1')
        self.assertTrue(report['magnets'] and all(len(row['coil_bounds']) == 2 for row in report['magnets']))
        rows = {row['id']: row for row in flux_export.passive_rows(self.page.run_dir)}
        self.assertTrue(rows['interface']['files'])


class ToolWindowTests(WindowCase):
    def test_a_window_grows_with_its_content(self):
        top, body = ui_kit.window(self.root, 'T')
        text = tk.StringVar(master=top, value='short')
        tk.Label(body, textvariable=text).pack()
        button = tk.Button(body, text='OK')
        button.pack(side='bottom')
        ui_kit.show(top, self.root)
        pump(self.root, top.winfo_viewable)
        height = top.winfo_height()
        text.set('a\nb\nc\nd\ne')
        self.assertTrue(pump(self.root, lambda: top.winfo_height() > height and top.winfo_height() >= top.winfo_reqheight()))
        self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
        top.destroy()

    def test_export_window(self):
        rows = [flux_export.design_row(dict(cell='COIL')), flux_export.candidate_row(None, None)] + flux_export.passive_rows(self.run_folder())
        window = tool_windows.ExportWindow(self.root, rows)
        self.assertIn('disabled', window.button.state())                      # no folder yet
        window.folder.set(str(self.dir / 'out'))
        window.chosen['gds'].set(False)
        window._update()
        self.assertEqual(sorted(Path(p).name for p in window.export()), ['COIL.design.json', 'COIL.nport.json', 'COIL.s2p', 'interface.flux.json'])
        self.askyesno.assert_not_called()
        self.askyesno.return_value = False
        self.assertIsNone(window.export())                                    # asks before it replaces
        self.assertIn('COIL.s2p', self.askyesno.call_args[0][1])
        window.top.destroy()

    def test_pack_window(self):
        store = tool_windows.pack_store
        tree = self.dir / 'flux'
        folder = self.dir / 'probe'
        folder.mkdir()
        (tree / 'packs').mkdir(parents=True)
        (folder / '__init__.py').write_text('')
        (folder / 'pack.json').write_text(json.dumps(dict(
            schema='vco.pack.v2', id='probe.passive', kind='passive', family='probe', version='1.0', order=9, license='MIT',
            name=dict(en='Probe'), summary=dict(en='test'), provides=dict(structures=['probe']))))
        zipped = store.build_zip(folder, self.dir / 'probe.zip')['zip']
        window = tool_windows.PacksWindow(self.root, root=tree)
        self.assertEqual(list(window.rows), ['differential_inductor.passive'])
        window.tree.selection_set('differential_inductor.passive')
        self.root.update()
        self.assertIn('disabled', window.remove_button.state())               # part of Flux
        with mock.patch.object(store, '_load_check', return_value=dict(folders=dict(probe=None))):
            self.askyesno.return_value = False
            window.install(zipped)
            self.assertNotIn('probe.passive', store.installed(tree))          # not trusted: nothing happens
            self.askyesno.return_value = True
            window.install(zipped)
            self.assertTrue(pump(self.root, lambda: not window.busy))
            self.assertIn('Restart Flux', window.note.get())
            window.verify()
            self.assertTrue(pump(self.root, lambda: not window.busy))
            self.assertEqual(window.tree.set('probe.passive', 'state'), 'checked')
            (tree / 'packs' / 'probe' / '__init__.py').write_text('# changed\n')
            window.tree.selection_set('probe.passive')
            window.remove()                                                   # asks again: a file was changed
            self.assertTrue(pump(self.root, lambda: 'probe.passive' not in window.rows))
        self.assertIn('Delete the changed files too', self.askyesno.call_args[0][1])
        self.assertEqual(store.installed(tree), {})
        window.top.destroy()


class CommandTests(Folder):
    def test_gui_hands_its_options_to_the_window(self):
        import app
        with mock.patch.object(app, 'main', return_value=0) as main:
            self.assertEqual(flux_cli.main(['gui', '--profile', 'p.json']), 0)
        self.assertEqual(main.call_args[0][0], ['--profile', 'p.json'])
        with mock.patch('sys.stdout'), self.assertRaises(SystemExit) as caught:
            app.main(['--help'], prog='flux_cli.py gui')
        self.assertEqual(caught.exception.code, 0)

    def test_the_options_are_those_of_the_window(self):
        text = (ROOT / 'app.py').read_text(encoding='utf-8')
        for option in flux_cli.GUI_OPTIONS + ('--example',):
            self.assertIn("parser.add_argument('%s'" % option, text)

    def test_tune_takes_the_leg_limits_file(self):
        row = dict(legs={}, windings={}, shift=dict(range=[0, 1]))
        (self.dir / 'limits.json').write_text(json.dumps(dict(schema='vco.layout.leg_limits.v1', magnets=dict(L1=row))))
        request = self.dir / 'request.json'
        request.write_text(json.dumps(dict(iface=str(self.interface()), magnet='L1', legs='limits.json')))
        out = str(self.dir / 'out.json')
        with mock.patch.object(flux_api, 'passive_tune', return_value=dict(ok=True)) as tune, mock.patch('sys.stdout'):
            self.assertEqual(flux_cli.main(['tune', '--request', str(request), '--out', out]), 0)
            self.assertEqual(tune.call_args[1]['legs'], row)
            request.write_text(json.dumps(dict(iface=str(self.interface()), magnet='L2', legs='limits.json')))
            self.assertEqual(flux_cli.main(['tune', '--request', str(request), '--out', out]), 2)
        self.assertIn('no magnet L2', Path(out).read_text())


if __name__ == '__main__':
    unittest.main()
