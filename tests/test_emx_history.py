"""Past runs: kept in the runtime folder, listed again by a new process, loaded without a solve, deleted safely."""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

import emx_history
import emx_page
from emx_charts import FREQUENCY

FIELDS = [dict(name='width', label='Width', type='float', current=5.0)]
ROOT = Path(__file__).resolve().parents[1]
FREQUENCIES = [1e9, 2e9, 4e9]


def config(widths=(4.0, 6.0)):
    axes = [dict(name='width', sampling='choices', values=list(widths), group='', enabled=True)] if widths else []
    return dict(mode='sweep', axes=axes, objectives=[], constraints=[],
                emx=dict(frequencies_hz=FREQUENCIES, emx_executable='/opt/emx', timeout_seconds=1800))


def rows(folder, widths=(4.0, 6.0)):
    result = []
    for index, width in enumerate(widths):
        snp = folder / 'results' / ('c%d.s2p' % index)
        snp.write_text('! presentation fixture %d\n' % index)
        result.append(dict(id='c%d' % index, status='completed', values=dict(width=width), snp_path=str(snp),
                           network=dict(ports=['P1', 'P2'], frequencies_hz=FREQUENCIES,
                                        snp_sha256=hashlib.sha256(snp.read_bytes()).hexdigest()),
                           metrics=[dict(frequency_hz=f, L=(index + 1) * .1 + f * 1e-12, Q=8.0) for f in FREQUENCIES]))
    return result


def make_run(workspace, run_id='a1b2c3', widths=(4.0, 6.0), ended=True, parent=None):
    """A run folder as a campaign leaves it."""
    folder = Path(parent or emx_history.runtime_root(workspace) / 'emx_campaigns') / ('flux_emx_' + run_id)
    (folder / 'results').mkdir(parents=True)
    listed = rows(folder, widths)
    meta = dict(schema='flux.emx.campaign.v1', run_id=run_id, config=config(widths),
                identity=dict(workspace=str(workspace), library='lib', technology='t'),
                design=dict(model='octagonal_inductor', library='lib', cell='L_TANK', parameters={}))
    (folder / 'campaign.json').write_text(json.dumps(meta))
    (folder / 'index.json').write_text(json.dumps([{k: v for k, v in row.items() if k != 'metrics'} for row in listed]))
    if ended:
        (folder / 'completion.json').write_text(json.dumps(dict(status='completed', counts=dict(completed=len(listed)))))
    return folder, meta, listed


def keep(workspace, folder, meta, listed, charts=()):
    line = emx_history.summary(meta['run_id'], meta['run_id'], folder, meta['design'], meta['config'], rows=listed, status='completed')
    shown = emx_history.snapshot(dict(identity=meta['identity'], design=meta['design'], fields=FIELDS, runtime=dict(environment=dict(SECRET='x'))),
                                 meta['config'], listed, [], charts)
    emx_history.save(workspace, line, shown)
    return line


class Folders(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name) / 'ws'
        self.workspace.mkdir()


class StoreTests(Folders):
    def test_a_kept_run_is_listed_and_read_back_without_the_runtime(self):
        folder, meta, listed = make_run(self.workspace)
        keep(self.workspace, folder, meta, listed)
        line, = emx_history.scan(self.workspace)
        self.assertEqual((line['mode'], line['completed'], line['cell'], line['parameters']), ('sweep', 2, 'L_TANK', ['width']))
        record = emx_history.load(self.workspace, line['id'])
        self.assertNotIn('runtime', record['shown']['source'])
        self.assertNotIn('SECRET', json.dumps(record))
        self.assertNotIn('emx_executable', record['shown']['config']['emx'])
        self.assertEqual(record['shown']['rows'][1]['metrics'], listed[1]['metrics'])
        self.assertEqual([p.name for p in emx_history.history_root(self.workspace).glob('.*')], [])

    def test_runs_from_before_appear_from_their_folders(self):
        make_run(self.workspace, 'old1')
        make_run(self.workspace, 'old2', widths=())
        (emx_history.runtime_root(self.workspace) / 'emx_campaigns' / '20260101-action').mkdir()
        lines = {line['id']: line for line in emx_history.scan(self.workspace)}
        self.assertEqual(set(lines), {'old1', 'old2'})
        self.assertEqual((lines['old1']['mode'], lines['old2']['mode']), ('sweep', 'single'))
        shown = emx_history.open_run(self.workspace, lines['old1'])
        self.assertEqual([row['id'] for row in shown['rows']], ['c0', 'c1'])

    def test_damaged_index_record_and_folder_are_survived(self):
        folder, meta, listed = make_run(self.workspace)
        keep(self.workspace, folder, meta, listed)
        root = emx_history.history_root(self.workspace)
        (root / 'index.json').write_text('{broken')
        (root / 'bad.json').write_text('[]')
        broken, _meta, _listed = make_run(self.workspace, 'zz')
        (broken / 'campaign.json').write_text('{')
        line, = emx_history.scan(self.workspace)
        self.assertEqual(line['id'], 'a1b2c3')
        shutil.rmtree(str(folder))
        line, = emx_history.scan(self.workspace)
        shown = emx_history.open_run(self.workspace, line)
        self.assertEqual(shown['rows'][0]['metrics'], listed[0]['metrics'])
        (root / 'a1b2c3.json').write_text('{')
        with self.assertRaisesRegex(ValueError, 'missing'):
            emx_history.open_run(self.workspace, line)

    def test_a_line_saved_before_the_end_picks_up_the_end(self):
        folder, meta, listed = make_run(self.workspace, ended=False)
        line = emx_history.summary(meta['run_id'], meta['run_id'], folder, meta['design'], meta['config'], rows=listed[:1])
        emx_history.save(self.workspace, line)
        self.assertEqual(emx_history.scan(self.workspace)[0]['completed'], 1)
        (folder / 'completion.json').write_text(json.dumps(dict(status='completed', counts=dict(completed=2))))
        self.assertEqual(emx_history.scan(self.workspace)[0]['completed'], 2)
        # the folder knows more rows than the line saved without a table
        self.assertEqual(len(emx_history.open_run(self.workspace, emx_history.scan(self.workspace)[0])['rows']), 2)

    def test_delete_removes_record_and_run_folder_only(self):
        folder, meta, listed = make_run(self.workspace)
        other, _meta, _listed = make_run(self.workspace, 'other')
        keep(self.workspace, folder, meta, listed)
        self.assertEqual(emx_history.delete(self.workspace, meta['run_id']), '')
        self.assertFalse(folder.exists())
        self.assertTrue(other.exists())
        self.assertEqual([line['id'] for line in emx_history.scan(self.workspace)], ['other'])

    def test_delete_keeps_folders_outside_the_runtime_folder(self):
        folder, meta, listed = make_run(self.workspace, parent=Path(self.temp.name) / 'elsewhere')
        keep(self.workspace, folder, meta, listed)
        self.assertIn('not inside the runtime folder', emx_history.delete(self.workspace, meta['run_id']))
        self.assertTrue((folder / 'campaign.json').is_file())
        self.assertEqual(emx_history.scan(self.workspace), [])

    def test_delete_does_not_follow_links_or_take_another_run(self):
        outside, meta, listed = make_run(self.workspace, parent=Path(self.temp.name) / 'elsewhere')
        campaigns = emx_history.runtime_root(self.workspace) / 'emx_campaigns'
        campaigns.mkdir(parents=True)
        (campaigns / 'link').symlink_to(outside)
        keep(self.workspace, campaigns / 'link', meta, listed)
        self.assertIn('kept', emx_history.delete(self.workspace, meta['run_id']))
        self.assertTrue(outside.is_dir())
        folder, meta, listed = make_run(self.workspace, 'mine')
        line = keep(self.workspace, folder, meta, listed)
        (folder / 'campaign.json').write_text(json.dumps(dict(meta, run_id='somebody')))
        self.assertIn('does not hold this run', emx_history.delete(self.workspace, line['id']))
        self.assertTrue(folder.is_dir())
        with self.assertRaisesRegex(ValueError, 'Invalid history id'):
            emx_history.delete(self.workspace, '../x')

    def test_a_run_that_may_be_running_is_not_deleted(self):
        folder, meta, listed = make_run(self.workspace, ended=False)
        line = keep(self.workspace, folder, meta, listed)
        with self.assertRaisesRegex(ValueError, 'may be running'):
            emx_history.delete(self.workspace, line['id'])
        self.assertTrue(folder.is_dir())
        self.assertFalse(emx_history.may_be_running(line, now=time.time() + 3 * 3600))

    def test_several_hundred_runs_list_quickly(self):
        folder, meta, listed = make_run(self.workspace)
        for number in range(400):
            keep(self.workspace, folder, dict(meta, run_id='r%d' % number), listed)
        start = time.monotonic()
        self.assertEqual(len(emx_history.scan(self.workspace)), 400)
        self.assertLess(time.monotonic() - start, 1.0)


class FakeCampaign:
    """Stands for a solve: the run folder and the events a campaign would give."""
    made = []

    def __init__(self, source, settings):
        import queue
        self.source, self.config, self.events = source, settings, queue.Queue()
        self.run_id, self.is_running, self.output_dir = 'feed1234', False, None
        FakeCampaign.made.append(self)

    def start(self):
        workspace = self.source['identity']['workspace']
        folder, _meta, listed = make_run(workspace, self.run_id)
        self.output_dir = str(folder)
        bare = [{k: v for k, v in row.items() if k != 'metrics'} for row in listed]
        self.events.put(dict(run_id=self.run_id, type='candidate', row=bare[0]))
        self.events.put(dict(run_id=self.run_id, type='complete', rows=bare, status='completed', output_dir=self.output_dir))


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires a private X display')
class PageHistoryTests(Folders):
    def setUp(self):
        super().setUp()
        self.source = dict(fields=copy.deepcopy(FIELDS), identity=dict(workspace=str(self.workspace), library='lib', technology='t'),
                           design=dict(model='octagonal_inductor', library='lib', cell='L_TANK', parameters={}),
                           definition=dict(emx_metrics=['L', 'Q']), port_contract=dict(terminals=[]))
        self.root = tk.Tk()
        self.root.geometry('1280x800')
        self.page = emx_page.EMXPage(self.root, lambda: copy.deepcopy(self.source))
        self.page.pack(fill='both', expand=True)
        self.page.refresh_source()
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.page.destroy)
        for name in ('showerror', 'showinfo'):
            patcher = mock.patch('emx_page.messagebox.' + name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        FakeCampaign.made = []

    def wait(self, condition, seconds=8):
        end = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), end, 'timed out: %s' % self.page.status.get())
            self.root.update()
            time.sleep(.02)

    def run_once(self):
        """A run whose S-parameters count as read, so that no file is parsed."""
        def hydrate(ident, signature):
            row = self.page.rows[ident]
            if row.get('status') == 'completed':
                row['metrics'] = [dict(frequency_hz=f, L=(int(ident[1]) + 1) * .1 + f * 1e-12, Q=8.0) for f in FREQUENCIES]
                self.page._hydrate_state[ident] = (signature, 0)
        self.page._queue_hydration = hydrate
        with mock.patch('emx_campaign.Campaign', FakeCampaign):
            self.page.start()
        self.wait(lambda: len(self.page.rows) == 2 and FakeCampaign.made[0].events.empty())
        del self.page._queue_hydration

    def test_a_finished_run_is_kept_with_its_charts(self):
        self.run_once()
        self.wait(lambda: self.page.history_panel.lines)
        self.page._refresh_chart_choices()
        self.page.new_chart()
        self.page.chart_vars['x'].set(FREQUENCY)
        self.page.chart_vars['y'].set('L')
        self.page._apply_chart_editor()
        self.page._history_flush()
        record = emx_history.load(self.workspace, 'feed1234')
        self.assertEqual(len(record['shown']['rows']), 2)
        self.assertEqual(record['shown']['charts'][-1]['x'], FREQUENCY)
        self.assertTrue(record['shown']['rows'][0]['metrics'])

    def test_history_stays_below_the_other_settings(self):
        for mode in ('single', 'sweep', 'optimize'):
            self.page.mode.set(mode)
            self.root.update()
            packed = self.page.history_panel.master.pack_slaves()
            self.assertIs(packed[-1], self.page.history_panel)

    def test_load_shows_the_run_without_solving_or_changing_settings(self):
        folder, meta, listed = make_run(self.workspace)
        keep(self.workspace, folder, meta, listed, charts=[dict(mode='sweep', x=FREQUENCY, y='L', new_page=True)])
        self.page._history_refresh()
        self.wait(lambda: 'a1b2c3' in self.page.history_panel.lines)
        self.page.mode.set('optimize')
        self.page.axes = {'width': dict(name='width', sampling='linear', minimum=1, maximum=2, count=2, group='')}
        before = copy.deepcopy(self.page.axes)
        self.page.history_panel.tree.selection_set('a1b2c3')
        self.root.update()
        with mock.patch('emx_campaign.Campaign') as campaign:
            self.page.history_panel.load_button.invoke()
            self.wait(lambda: len(self.page.rows) == 2 and not self.page._loading)
            campaign.assert_not_called()
        self.assertEqual(self.page.axes, before)
        self.assertEqual(self.page.mode.get(), 'sweep')                       # the run type is that of the run shown
        self.assertEqual([chart['spec']['x'] for chart in self.page.charts], [FREQUENCY])
        self.assertEqual(self.page.rows['c1']['metrics'], listed[1]['metrics'])
        self.assertIn('Loaded 2 results', self.page.status.get())
        self.assertTrue(self.page.settings_summary.get().startswith('Next run: ') or self.page.settings_problem)
        self.showerror.assert_not_called()

    def test_results_below_a_rule_and_the_way_to_passive_top(self):
        self.run_once()
        row = self.page.rows['c1']
        row['warnings'] = [dict(code='turn_spacing', message='Turn spacing 2.00 is below 2.01.'), dict(code='signoff_required', message='x')]
        self.page._refresh_results()
        self.assertIn('breaks PDK rule: Turn spacing 2.00 is below 2.01.', str(self.page.results.item('c1')))
        self.assertNotIn('breaks', str(self.page.results.item('c0')))
        self.page.use_candidate = mock.Mock()
        self.page.results.selection_set('c1')
        self.root.update()
        self.assertIn('Turn spacing 2.00 is below 2.01.', self.page.result_target.get())
        self.page.result_buttons[-1].invoke()
        self.assertEqual(self.page.use_candidate.call_args[0][0]['id'], 'c1')

    def test_a_loaded_run_says_what_it_was_solved_with(self):
        self.assertEqual(emx_page.solved_with(dict(emx=dict(frequencies_hz=[1e9, 3e9, 35e9], edge_um=1.5))),
                         '  Solved at 1–35 GHz, 3 points, mesh 1.5 µm.')
        self.assertEqual(emx_page.solved_with({}), '')

    def test_results_with_leg_pins_are_not_sent_to_the_fitter(self):
        self.assertEqual(emx_page.leg_pin_ports(dict(leg_pins=dict(L1=[dict(name='A'), dict(name='B')], L2=[dict(name='L2')]))), ['A', 'B'])
        self.assertEqual(emx_page.leg_pin_ports(None), [])

    def test_load_without_the_run_folder_uses_the_stored_copy(self):
        folder, meta, listed = make_run(self.workspace)
        keep(self.workspace, folder, meta, listed)
        shutil.rmtree(str(folder))
        self.page._history_refresh()
        self.wait(lambda: 'a1b2c3' in self.page.history_panel.lines)
        self.page.load_history(self.page.history_panel.lines['a1b2c3'])
        self.wait(lambda: len(self.page.rows) == 2 and not self.page._loading)
        self.root.update()
        self.assertIn('S-parameter files are missing', self.page.status.get())
        self.assertEqual(self.page.rows['c0']['metrics'], listed[0]['metrics'])
        self.assertTrue(self.page.charts)

    def test_delete_asks_first_and_clears_the_shown_run(self):
        folder, meta, listed = make_run(self.workspace)
        keep(self.workspace, folder, meta, listed)
        self.page._history_refresh()
        self.wait(lambda: 'a1b2c3' in self.page.history_panel.lines)
        self.page.load_history(self.page.history_panel.lines['a1b2c3'])
        self.wait(lambda: len(self.page.rows) == 2 and not self.page._loading)
        line = self.page.history_panel.lines['a1b2c3']
        with mock.patch('emx_page.messagebox.askyesno', return_value=False):
            self.page.delete_history(line)
        self.assertTrue(folder.is_dir())
        with mock.patch('emx_page.messagebox.askyesno', return_value=True):
            self.page.delete_history(line)
        self.assertFalse(folder.exists())
        self.assertEqual(self.page.rows, {})
        self.assertEqual(self.page.charts, [])
        self.wait(lambda: not self.page.history_panel.lines)

    def test_a_running_run_cannot_be_deleted(self):
        self.run_once()
        self.wait(lambda: 'feed1234' in self.page.history_panel.lines)
        self.page.campaign.is_running = True
        with mock.patch('emx_page.messagebox.askyesno', return_value=True) as ask:
            self.page.delete_history(self.page.history_panel.lines['feed1234'])
        ask.assert_not_called()
        self.assertIn('in use', self.showerror.call_args[0][1])
        self.page.campaign.is_running = False

    def test_a_new_process_lists_and_loads_the_run(self):
        self.run_once()
        self.page._history_flush()
        script = '''
import json, sys, time, tkinter as tk
import emx_page
workspace = sys.argv[1]
root = tk.Tk()
page = emx_page.EMXPage(root, lambda: (_ for _ in ()).throw(ValueError('No layout yet.')), workspace=lambda: workspace)
page.pack()
def wait(condition):
    end = time.monotonic() + 8
    while not condition():
        assert time.monotonic() < end, page.status.get()
        root.update(); time.sleep(.02)
wait(lambda: page.history_panel.lines)
line = page.history_panel.lines['feed1234']
page.load_history(line)
wait(lambda: len(page.rows) == 2 and not page._loading)
print(json.dumps([line['completed'], sorted(page.rows), len(page.rows['c1']['metrics']), len(page.charts)]))
page.destroy(); root.destroy()
'''
        done = subprocess.run([sys.executable, '-B', '-c', script, str(self.workspace)], cwd=str(ROOT), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, timeout=60,
                              env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertEqual(done.returncode, 0, done.stderr)
        completed, idents, samples, charts = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual((completed, idents, samples), (2, ['c0', 'c1'], len(FREQUENCIES)))
        self.assertGreater(charts, 0)


if __name__ == '__main__':
    unittest.main()
