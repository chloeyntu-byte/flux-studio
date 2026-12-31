"""The EM page: chart pages, self-resonance in the table, paired ranges and goal values in pH."""
import copy
import os
import queue
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
from types import SimpleNamespace
from unittest import mock

import emx_page
from emx_chart_pages import grid_columns
from emx_charts import FREQUENCY
from emx_search import SearchSpace
from result_data import self_resonance, srf_text

FIELDS = [dict(name='width', label='Width', type='float', current=5.0),
          dict(name='spacing', label='Spacing', type='float', current=3.0),
          dict(name='diameter', label='Diameter', type='float', current=100.0)]
SOURCE = dict(fields=FIELDS, identity=dict(library='lib', cell='cell'), design=dict(model='ind', library='lib', cell='cell'),
              definition=dict(emx_metrics=['L', 'Q']), port_contract=dict(terminals=[]))


def response(*points, key='L'):
    return [{'frequency_hz': f, key: value} for f, value in points]


class SelfResonanceTests(unittest.TestCase):
    def test_crossing_is_interpolated_on_the_reactance(self):
        # X = 2 pi f L: +10 at 10 GHz and -30 at 20 GHz (in units of 2 pi 1e9) cross at 12.5 GHz.
        entry = self_resonance(response((1e9, 1.0), (10e9, 1.0), (20e9, -1.5)))['SRF']
        self.assertEqual(entry[0], 'at')
        self.assertAlmostEqual(entry[1], 12.5e9)
        self.assertEqual(srf_text(entry), '12.5')

    def test_without_a_crossing_nothing_is_extrapolated(self):
        self.assertEqual(srf_text(self_resonance(response((1e9, 1.0), (30e9, 4.0)))['SRF']), '> 30')
        self.assertEqual(srf_text(self_resonance(response((40e9, -1.0), (60e9, -.5)))['SRF']), '< 40')
        self.assertEqual(self_resonance([dict(frequency_hz=1e9, Q=4)]), {})
        self.assertEqual(srf_text(None), '—')

    def test_first_crossing_of_each_winding_without_dc_or_missing_points(self):
        rows = [dict(frequency_hz=0.0), dict(frequency_hz=1e9, Lp=1.0, Ls=2.0), dict(frequency_hz=2e9, untrusted=True),
                dict(frequency_hz=4e9, Lp=-1.0, Ls=2.0), dict(frequency_hz=5e9, Lp=1.0, Ls=2.0),
                dict(frequency_hz=8e9, Lp=-1.0, Ls=2.5)]
        found = self_resonance(rows)
        self.assertAlmostEqual(found['SRFp'][1], 1.6e9)
        self.assertEqual(found['SRFs'], ('above', 8e9))


class PairedSearchTests(unittest.TestCase):
    def axis(self, name, low, high, count, group=''):
        return dict(name=name, sampling='linear', minimum=low, maximum=high, count=count, group=group)

    def test_different_ranges_move_point_by_point(self):
        space = SearchSpace(FIELDS, [self.axis('width', 4, 8, 3, 'g'), self.axis('spacing', 2, 3, 3, 'g')])
        self.assertEqual(space.size, 3)
        self.assertEqual(list(space.iter_sweep())[1], dict(width=6.0, spacing=2.5))

    def test_unequal_counts_are_refused_with_the_numbers(self):
        with self.assertRaisesRegex(ValueError, 'width has 3, spacing has 4'):
            SearchSpace(FIELDS, [self.axis('width', 4, 8, 3, 'g'), self.axis('spacing', 2, 3, 4, 'g')])


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires a private X display')
class PageTestCase(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.geometry('1280x800')
        self.current = copy.deepcopy(SOURCE)
        self.page = emx_page.EMXPage(self.root, lambda: copy.deepcopy(self.current))
        self.page.pack(fill='both', expand=True)
        self.page.refresh_source()
        self.errors = []
        patcher = mock.patch('emx_page.messagebox.showerror', side_effect=lambda title, text, **_k: self.errors.append(text))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root.update()

    def tearDown(self):
        self.page.destroy()
        self.root.destroy()


class PairButtonTests(PageTestCase):
    def give(self, name, low, high, count):
        page = self.page
        page.field_tree.selection_set(name)
        page._selected_field()
        page.edit['minimum'].set(str(low))
        page.edit['maximum'].set(str(high))
        page.edit['count'].set(str(count))
        page.set_axis()

    def select(self, *names):
        self.page.field_tree.selection_set(names)
        self.page._selected_field()

    def test_pair_and_unpair(self):
        page = self.page
        self.give('width', 4, 8, 3)
        self.give('spacing', 2, 3, 3)
        self.give('diameter', 90, 110, 2)
        self.assertEqual(page._combinations, 18)
        self.select('width', 'spacing')
        self.assertEqual(page.pair_btn.cget('text'), 'Pair')
        page.toggle_pair()
        self.assertEqual(self.errors, [])
        self.assertEqual(page._combinations, 6)
        self.assertEqual([str(page.field_tree.set(n, 'pair')) for n in ('width', 'spacing', 'diameter')], ['1', '1', ''])
        self.assertIn('Width, Spacing', page.pair_note.get())
        self.assertEqual(page.pair_btn.cget('text'), 'Unpair')
        page.toggle_pair()
        self.assertEqual(page._combinations, 18)
        self.assertEqual(page.pair_note.get(), '')
        self.assertFalse(any(a.get('group') for a in page.axes.values()))

    def test_unequal_counts_say_why_and_change_nothing(self):
        self.give('width', 4, 8, 3)
        self.give('spacing', 2, 3, 4)
        self.select('width', 'spacing')
        self.page.toggle_pair()
        self.assertIn('Width has 3, Spacing has 4', self.errors[-1])
        self.assertFalse(any(a.get('group') for a in self.page.axes.values()))

    def test_one_selection_or_a_missing_range_says_why(self):
        self.give('width', 4, 8, 3)
        self.select('width')
        self.page.toggle_pair()
        self.assertIn('two or more', self.errors[-1])
        self.select('width', 'spacing')
        self.page.toggle_pair()
        self.assertIn('Give Spacing a range first', self.errors[-1])

    def test_changing_one_of_a_pair_keeps_the_count_rule(self):
        self.give('width', 4, 8, 3)
        self.give('spacing', 2, 3, 3)
        self.select('width', 'spacing')
        self.page.toggle_pair()
        self.give('width', 4, 8, 5)
        self.assertIn('Unpair first', self.errors[-1])
        self.assertEqual(self.page.axes['width']['count'], 3)
        self.give('width', 5, 7, 3)
        self.assertEqual(self.page.axes['width']['minimum'], 5)
        self.assertTrue(self.page.axes['width']['group'])

    def test_removing_a_range_dissolves_its_pair(self):
        self.give('width', 4, 8, 3)
        self.give('spacing', 2, 3, 3)
        self.select('width', 'spacing')
        self.page.toggle_pair()
        self.select('width')
        self.page.remove_axis()
        self.assertEqual(self.page.axes['spacing']['group'], '')

    def test_saved_group_loads_as_a_pair(self):
        self.page.axes = {name: dict(name=name, enabled=True, sampling='linear', minimum=1.0, maximum=2.0, count=2, group='wg')
                          for name in ('width', 'spacing')}
        self.page._render_fields()
        self.assertEqual([str(self.page.field_tree.set(n, 'pair')) for n in ('width', 'spacing')], ['1', '1'])
        self.page._estimate()
        self.assertEqual(self.page._combinations, 2)


class GoalUnitTests(PageTestCase):
    def add(self, metric, rule, low, high='', kind='Objective'):
        v = self.page.goal_vars
        v['kind'].set(kind)
        self.page._goal_kind_changed()
        v['metric'].set(metric)
        v['rule'].set(rule)
        v['low'].set(low)
        v['high'].set(high)
        self.page._goal_apply(False)
        self.root.update()

    def lines(self, widget):
        return widget.get('1.0', 'end').split('\n')[0]

    def test_inductance_is_typed_in_pH_and_stored_in_nH(self):
        page = self.page
        page.mode.set('optimize')
        page._mode_changed()
        self.add('L', 'target', '250')
        self.assertTrue(self.lines(page.objectives).endswith('target, 0.25'), self.lines(page.objectives))
        self.assertEqual(page.config()['objectives'][0]['target'], 0.25)
        item = page.goal_tree.get_children()[0]
        self.assertEqual(page.goal_tree.set(item, 'value'), '250 pH')
        page.goal_vars['low'].set('')
        page.goal_tree.selection_set(item)
        page._goal_selected()
        self.assertEqual(page.goal_vars['low'].get(), '250')
        self.assertEqual(page.goal_rows['low'][2].cget('text'), 'pH')

    def test_limits_convert_both_ends_and_q_has_no_unit(self):
        page = self.page
        self.add('L', 'between', '100', '300', kind='Constraint')
        self.assertTrue(self.lines(page.constraints).endswith('between, 0.1:0.3'), self.lines(page.constraints))
        self.add('Q', '>=', '12', kind='Constraint')
        self.assertEqual(page.goal_rows['low'][2].cget('text'), '')
        values = [page.goal_tree.set(item, 'value') for item in page.goal_tree.get_children()]
        self.assertEqual(values, ['100 : 300 pH', '12.0'])

    def test_stored_nH_text_keeps_its_meaning(self):
        page = self.page
        page.objectives.insert('1.0', 'L, 5000000000, target, 1.5')
        page._goal_sync_tree()
        item = page.goal_tree.get_children()[0]
        self.assertEqual(page.goal_tree.set(item, 'value'), '1500 pH')
        self.assertEqual(page._parse_goals(self.lines(page.objectives))[0]['target'], 1.5)


def walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from walk(child)


class ChartTestCase(PageTestCase):
    """A finished sweep of three widths with hand-made responses (presentation only, not electromagnetic data)."""
    FREQUENCIES = [1e9, 2e9, 4e9, 8e9]

    def sweep(self, widths=(4.0, 6.0, 8.0), mode='sweep', objectives=()):
        page = self.page
        axes = [dict(name='width', sampling='choices', values=list(widths), group='')]
        config = dict(mode=mode, axes=axes, objectives=list(objectives), constraints=[],
                      emx=dict(frequencies_hz=self.FREQUENCIES))
        page.campaign = SimpleNamespace(config=config, source=copy.deepcopy(SOURCE), is_running=False,
                                        run_id='test', events=queue.Queue())
        page._queue_hydration = lambda ident, signature: None
        for index, width in enumerate(widths):
            metrics = [dict(frequency_hz=f, L=(index + 1) * .1 + f * 1e-12, Q=5 + index + f * 1e-10) for f in self.FREQUENCIES]
            row = dict(id=str(index), status='completed', values=dict(width=width), metrics=metrics, feasible=True,
                       violation=0, objective_values=[1.0] * len(objectives), objectives=[1.0] * len(objectives))
            page.rows[row['id']] = row
        page._refresh_results()
        page._refresh_chart_choices()

    def add(self, x, y='L', new_page=False):
        page = self.page
        if page._chart_action != 'add':
            page.new_chart()
        page.chart_vars['x'].set(x)
        page.chart_vars['y'].set(y)
        page._refresh_chart_choices()
        if x != FREQUENCY:
            page.chart_vars['y_frequency_hz'].set(str(self.FREQUENCIES[0]))
        page.placement.set('new' if new_page else 'same')
        page._apply_chart_editor()
        self.root.update()
        self.assertEqual(self.errors, [])
        return page.charts[-1]


class ChartEditorTests(ChartTestCase):
    def styles(self):
        return str(self.page.new_button.cget('style')), str(self.page.edit_button.cget('style'))

    def shown(self):
        return bool(self.page.chart_editor.winfo_manager())

    def test_new_and_edit_open_close_and_show_which_is_open(self):
        page = self.page
        self.sweep()
        page.new_chart()
        self.assertTrue(self.shown())
        self.assertEqual(self.styles(), ('Open.TButton', 'Bar.TButton'))
        page.new_chart()
        self.assertFalse(self.shown())
        self.assertEqual(self.styles(), ('Bar.TButton', 'Bar.TButton'))
        self.add('width')
        self.assertFalse(self.shown())
        page.edit_chart()
        self.assertTrue(self.shown())
        self.assertEqual(self.styles(), ('Bar.TButton', 'Open.TButton'))
        self.assertEqual(page.chart_apply.cget('text'), 'Update chart')
        page.new_chart()
        self.assertEqual(self.styles(), ('Open.TButton', 'Bar.TButton'))
        page.edit_chart()
        page.edit_chart()
        self.assertFalse(self.shown())

    def test_no_close_and_no_frequency_plot_button(self):
        self.sweep()
        self.page.new_chart()
        texts = [str(w.cget('text')) for w in walk(self.page) if isinstance(w, ttk.Button)]
        self.assertNotIn('Close', texts)
        self.assertNotIn('Frequency plot', texts)
        self.assertIn('Create schematic', ' '.join(texts))

    def assert_one_row(self, keys):
        self.root.update()
        boxes = [self.page.chart_combos.get(k) or self.page.chart_cells[k][1] for k in keys]
        self.assertEqual([k for k, v in self.page.chart_cells.items() if v[1].winfo_ismapped()], keys)
        self.assertEqual(len({box.winfo_y() for box in boxes}), 1)
        right = self.page.chart_editor.winfo_rootx() + self.page.chart_editor.winfo_width()
        for widget in boxes + [self.page.chart_apply]:
            self.assertGreater(widget.winfo_width(), 30)
            self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(), right)

    def test_every_input_stays_in_one_row(self):
        goals = [dict(metric=m, frequency_hz=1e9, kind='maximize') for m in ('L', 'Q')] + [dict(metric='L', frequency_hz=2e9, kind='maximize')]
        for width in ('1280x800', '1024x700'):
            self.root.geometry(width)
            self.sweep()
            self.page._open_chart_editor(None)
            self.page.new_chart()
            self.assert_one_row(['x', 'y', 'y_frequency_hz', 'placement'])
            self.sweep(mode='optimize', objectives=goals)
            self.page._open_chart_editor(None)
            self.page.new_chart()
            self.assert_one_row(['x', 'x_frequency_hz', 'y', 'y_frequency_hz', 'z', 'z_frequency_hz', 'placement'])


class FrequencyAxisTests(ChartTestCase):
    def lines(self, chart):
        return {item['ident'] for item in self.drawn(chart)}

    def drawn(self, chart):
        return [dict(ident=p[2], x=p[0]) for p in chart['plot'].points]

    def test_every_sweep_point_is_a_curve_and_no_frequency_is_asked(self):
        self.sweep()
        chart = self.add(FREQUENCY)
        self.page.edit_chart()
        self.root.update()
        self.assertFalse(self.page.chart_cells['y_frequency_hz'][1].winfo_ismapped())
        self.assertFalse(self.page.chart_cells['x_frequency_hz'][1].winfo_ismapped())
        self.assertEqual(len(chart['data']['series']), 3)
        self.assertEqual(self.lines(chart), {'0', '1', '2'})
        self.assertEqual(len(self.drawn(chart)), 3 * len(self.FREQUENCIES))
        self.assertEqual(chart['listing'].size(), 3)
        self.assertTrue(chart['page'].legend.winfo_ismapped())

    def test_curves_are_hidden_one_at_a_time_or_all(self):
        self.sweep()
        chart = self.add(FREQUENCY)
        page = chart['page']
        self.page._toggle_curve(chart, 1)
        self.assertEqual(self.lines(chart), {'0', '2'})
        self.assertTrue(chart['listing'].get(1).startswith('\u25a1'))
        self.page._toggle_curve(chart, 1)
        self.assertEqual(self.lines(chart), {'0', '1', '2'})
        page.none_button.invoke()
        self.assertEqual(self.drawn(chart), [])
        self.assertIn('hidden', chart['plot'].empty_text)
        self.assertEqual(chart['listing'].size(), 3)
        page.all_button.invoke()
        self.assertEqual(self.lines(chart), {'0', '1', '2'})

    def test_a_click_on_the_box_toggles_and_on_the_name_marks_the_result(self):
        self.sweep()
        chart = self.add(FREQUENCY)
        listing = chart['listing']
        x, y, _w, height = listing.bbox(2)
        listing.event_generate('<Button-1>', x=x + 3, y=y + height // 2)
        self.root.update()
        self.assertEqual(self.lines(chart), {'0', '1'})


class ChartGridTests(ChartTestCase):
    def test_at_most_three_in_a_row_and_four_as_two_by_two(self):
        self.assertEqual([grid_columns(n) for n in (1, 2, 3, 4, 5, 7)], [1, 2, 3, 2, 3, 3])
        self.sweep()
        for count in range(1, 8):
            self.add('width')
            page = self.page.chart_pages[0]
            self.assertEqual(len(self.page.chart_pages), 1)
            cells = [(int(c['frame'].grid_info()['row']), int(c['frame'].grid_info()['column'])) for c in page.charts]
            columns = grid_columns(count)
            self.assertEqual(cells, [divmod(i, columns) for i in range(count)])
            widths = [c['frame'].winfo_width() for c in page.charts]
            self.assertLessEqual(max(widths) - min(widths), 6, (count, widths))

    def test_new_page_and_removing_the_last_chart_of_a_page(self):
        self.sweep()
        first = self.add('width')
        second = self.add(FREQUENCY, new_page=True)
        third = self.add('width', y='Q')
        self.assertEqual(len(self.page.chart_notebook.tabs()), 2)
        self.assertIsNot(first['page'], second['page'])
        self.assertIs(second['page'], third['page'])
        self.page.delete_chart(first)
        self.assertEqual(len(self.page.chart_notebook.tabs()), 1)
        self.page.delete_chart(second)
        self.page.delete_chart(third)
        self.assertEqual(self.page.chart_notebook.tabs(), ())
        self.assertEqual(str(self.page.edit_button.cget('state')), 'disabled')

    def test_pages_and_hidden_curves_survive_saved_settings(self):
        self.sweep()
        self.add('width')
        chart = self.add(FREQUENCY, new_page=True)
        self.page._toggle_curve(chart, 0)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'settings.json')
            with mock.patch('emx_page.filedialog.asksaveasfilename', return_value=path):
                self.page.save_settings()
            self.page._clear_charts()
            with mock.patch('emx_page.filedialog.askopenfilename', return_value=path):
                self.page.load_settings()
        self.assertEqual(self.errors, [])
        self.root.update()
        self.assertEqual(len(self.page.chart_pages), 2)
        restored = self.page.charts[1]
        self.assertEqual(restored['spec'].get('hidden'), chart['spec'].get('hidden'))

if __name__ == '__main__':
    unittest.main()
