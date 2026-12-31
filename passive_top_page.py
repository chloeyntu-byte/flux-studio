"""The Passive_TOP page: open an interface (vco.interface.v1), look at the assembled passives, check, draw or simulate them.

The page adds no function of its own: the picture is ``flux_api.passive_assemble_interface``, the EM record is judged by
``flux_api.em_status``, and a run is ``flux_cli.py flow`` with a profile written into the run folder, in a process of its
own; the page follows the ``status.json`` of that run.
"""
import copy
import json
import math
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from _vendor.vco_shared.uikit import fieldwork_tk as fw
import flux_flow
import ui_kit

ROOT = Path(__file__).resolve().parent
TASKS = (('check', 'Check', 'Assemble and check only.  Nothing is written to a library.'),
         ('draw', 'Draw', 'Assemble, write the layout cell into the library and stream its GDS.  No simulation.'),
         ('solve', 'Draw + EMX', 'Draw, simulate with EMX, check the S-parameters and store the EM record in the interface.'))
RECORD = dict(fresh='EM record: up to date', stale='EM record: outdated', missing='EM record: none')
PALETTE = ('#F2C230', '#33D1DE', '#F28C4B', '#EC5AA5', '#7FB5FF', '#6FAE5C', '#9A8AE0', '#D98FB0')


def read_interface(path):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('schema') != flux_flow.INTERFACE:
        raise ValueError('%s is not an interface file (%s).' % (Path(path).name, flux_flow.INTERFACE))
    return data


def fresh_folder(path):
    """``path`` when it does not exist or is empty, else path-2, path-3 ...: a run never goes into an old run's folder."""
    path, number = Path(path), 1
    base = path
    while path.exists() and (not path.is_dir() or any(path.iterdir())):
        number += 1
        path = base.with_name('%s-%d' % (base.name, number))
    return path


def flow_profile(interface, out_dir, task, library, technology=None, em_spec=None, quick=False, files=None, base=None):
    """The profile of a run.  ``library``: the bound library's record (workspace, name, cds_lib) for draw / solve;
    ``technology``: a technology for a check; ``base``: an opened profile whose other fields are kept."""
    data = copy.deepcopy(base or {})
    data.update(schema=flux_flow.PROFILE_SCHEMA, interface=str(interface), out_dir=str(out_dir))
    if task == 'check':
        data.pop('native', None)
        if technology is not None:
            data['technology'] = technology
    elif library is not None:
        data.pop('technology', None)
        data['native'] = dict(workspace=library['workspace'], library=library['name'], cds_lib=library['cds_lib'])
    emx = dict(data.get('emx') or {}, mode='solve' if task == 'solve' else 'none')
    if task == 'solve':
        emx.update(em_spec=dict(emx.get('em_spec') or {}, **(em_spec or {})), quick=bool(quick))
        options = dict({key: value for key, value in (files or {}).items() if value}, **(emx.get('options') or {}))
        if options:
            emx['options'] = options
    data['emx'] = emx
    return data


def solver_rows(profile, files=None):
    """[(name, value)] of the solver settings a run takes besides the three frequencies: the opened profile's EMX options,
    else the EM settings' files (the order of ``flow_profile``)."""
    emx = (profile or {}).get('emx') or {}
    options = dict({key: value for key, value in (files or {}).items() if value}, **(emx.get('options') or {}))
    points = options.pop('frequencies_hz', None)
    if isinstance(points, (list, tuple)) and points:
        text = '%d points, %g to %g GHz (profile)' % (len(points), min(points) / 1e9, max(points) / 1e9)
    else:
        text = 'chosen from the band above'
    rows = [('Frequencies', text)]
    process = options.pop('process_file', None)
    rows.append(('Process file', str(process) if process else 'found automatically'))
    rows += [(key.replace('_', ' ').capitalize(), value if isinstance(value, str) else json.dumps(value, default=str))
             for key, value in sorted(options.items())]
    harmonics = (emx.get('em_spec') or {}).get('harmonics')
    if harmonics is not None:
        rows.append(('Harmonics', str(harmonics)))
    rows += [(key.capitalize() + ' check', 'off') for key in ('spectre', 'capacity') if emx.get(key) is False]
    return rows


def value_text(value):
    return '%.6g' % value if isinstance(value, float) else str(value)


def field_text(name):
    return dict(pgs_extent='shield half-size', ring_extent='ring half-size').get(name, name.replace('_', ' '))


def cell_problem(library, cell, solve):
    """Why ``cell`` cannot be written to the library, or ''.  A library that does not exist yet has no cells."""
    import workspace_library
    try:
        mapping = library.get('cds_lib') or Path(library['workspace']) / 'cds.lib'
        path = workspace_library.parse_cds_lib(mapping)[0].get(library['name'])
        taken = [name for name in [cell] + ([cell + '_EM'] if solve else []) if path is not None and (Path(path) / name).exists()]
    except (KeyError, OSError, TypeError, ValueError):
        return ''                                                  # the run says what is wrong with the library
    return '%s is already in library %s and is never overwritten: give another cell name.' % (taken[0], library['name']) if taken else ''


def free_cell(library, cell):
    base, number = cell, 1
    while library and cell_problem(library, cell, True):
        number += 1
        cell = '%s_%d' % (base, number)
    return cell


class CandidateWindow:
    """Which magnet takes the coil of an EM result, and what changes."""

    def __init__(self, page, ident, design, names, technology):
        self.page, self.ident, self.design, self.technology, self.out = page, ident, design, technology, None
        self.top, body = ui_kit.window(page, 'Use result in Passive_TOP', 'Result %s' % ident)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text='Magnetic').grid(row=0, column=0, sticky='w', padx=(0, 12))
        self.name = tk.StringVar(master=self.top, value=names[0])
        box = ttk.Combobox(body, textvariable=self.name, values=names, state='readonly', width=24)
        box.grid(row=0, column=1, sticky='w')
        box.bind('<<ComboboxSelected>>', lambda _e: self.update())
        self.table = page._table(body, (('field', 'Size', 200), ('old', 'Now', 110), ('new', 'Result', 110)), 6)
        self.table.grid(row=1, column=0, columnspan=2, sticky='nsew', pady=(12, 8))
        self.note = tk.StringVar(master=self.top, value='')
        ttk.Label(body, textvariable=self.note, style='Muted.TLabel', wraplength=430, justify='left').grid(row=2, column=0, columnspan=2, sticky='w')
        bar = ttk.Frame(body)
        bar.grid(row=3, column=0, columnspan=2, sticky='e', pady=(14, 0))
        ttk.Button(bar, text='Cancel', command=self.top.destroy).pack(side='left')
        self.button = ttk.Button(bar, text='Use this coil', style='Primary.TButton', command=self.use)
        self.button.pack(side='left', padx=(12, 0))
        self.update()
        ui_kit.show(self.top, page)

    def update(self):
        import interface_candidate
        self.table.delete(*self.table.get_children())
        try:
            self.out, changes, notes = interface_candidate.apply(self.page.data, self.name.get(), self.design, self.technology)
        except (KeyError, TypeError, ValueError) as exc:
            self.out, changes, notes = None, [], [str(exc)]
        self.changes = changes
        for key, old, new in changes:
            self.table.insert('', 'end', values=(field_text(key), value_text(old), value_text(new)))
        if self.out is not None:
            notes = notes + ['Place, leg contacts, taps and target inductance stay as in the interface.' if changes else
                             'This magnet already has these sizes.']
        self.note.set('\n'.join(notes))
        self.button.configure(state='normal' if changes else 'disabled')

    def use(self):
        name, out, changes = self.name.get(), self.out, self.changes
        self.top.destroy()
        self.page.take_candidate(name, self.ident, out, changes)


class LayoutView(tk.Canvas):
    """A small top view: metal by layer, pin names; wheel zooms, drag moves, double click fits."""

    def __init__(self, parent):
        tk.Canvas.__init__(self, parent, bg=fw.PLOT_BG, highlightthickness=1, highlightbackground=fw.LINE, bd=0)
        self.geometry_data, self.message, self.note, self.colors = None, '', '', {}
        self.center, self.factor, self._drag = (0.0, 0.0), 1.0, None
        self.bind('<Configure>', lambda _e: self.draw())
        self.bind('<Double-Button-1>', lambda _e: self.fit())
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<B1-Motion>', self._move)
        for name, step in (('<Button-4>', 1.25), ('<Button-5>', .8)):
            self.bind(name, lambda e, s=step: self._wheel(e, s))
        self.bind('<MouseWheel>', lambda e: self._wheel(e, 1.25 if e.delta > 0 else .8))

    def show(self, geometry, orders=None, message='', note=''):
        self.geometry_data, self.message, self.note = geometry, message, note
        orders = orders or {}
        layers = sorted({p['layer'] for p in (geometry or {}).get('polygons', [])}, key=lambda name: -orders.get(name, 0))
        self.colors = {name: PALETTE[i % len(PALETTE)] for i, name in enumerate(layers)}
        self.orders = orders
        self.fit()

    def fit(self):
        self.factor = 1.0
        if self.geometry_data:
            (x0, y0), (x1, y1) = self.geometry_data['bounds']
            self.center = ((x0 + x1) / 2, (y0 + y1) / 2)
        self.draw()

    def _scale(self):
        (x0, y0), (x1, y1) = self.geometry_data['bounds']
        return self.factor * min(max(self.winfo_width() - 90, 20) / max(x1 - x0, 1e-3), max(self.winfo_height() - 60, 20) / max(y1 - y0, 1e-3))

    def xy(self, x, y):
        scale = self._scale()
        return self.winfo_width() / 2 + (x - self.center[0]) * scale, self.winfo_height() / 2 - (y - self.center[1]) * scale

    def _wheel(self, event, step):
        if self.geometry_data and .3 <= self.factor * step <= 40:
            scale = self._scale()
            dx, dy = (event.x - self.winfo_width() / 2) / scale, (self.winfo_height() / 2 - event.y) / scale
            self.center = (self.center[0] + dx * (1 - 1 / step), self.center[1] + dy * (1 - 1 / step))
            self.factor *= step
            self.draw()
        return 'break'

    def _press(self, event):
        self._drag = (event.x, event.y, self.center)

    def _move(self, event):
        if self._drag and self.geometry_data:
            x, y, start = self._drag
            scale = self._scale()
            self.center = (start[0] - (event.x - x) / scale, start[1] + (event.y - y) / scale)
            self.draw()

    def draw(self):
        self.delete('all')
        width, height = self.winfo_width(), self.winfo_height()
        fonts = ui_kit.fonts(self)
        if not self.geometry_data:
            self.create_text(width / 2, height / 2, text=self.message, fill=fw.DIM, font=fonts['body'], width=max(200, width - 80), justify='center')
            return
        for polygon in sorted(self.geometry_data['polygons'], key=lambda p: self.orders.get(p['layer'], 0)):
            color = self.colors[polygon['layer']]
            self.create_polygon(*[v for point in polygon['points'] for v in self.xy(*point)], fill=color, outline=color, tags=('metal',))
        boxes = []
        for port in self.geometry_data.get('ports', []):
            (x0, y0), (x1, y1) = port['bbox']
            ax, ay = self.xy(x0, y1)
            bx, by = self.xy(x1, y0)
            self.create_rectangle(ax - 1, ay - 1, bx + 1, by + 1, outline='#FFFFFF', width=1, tags=('pin',))
            side = -1 if (x0 + x1) / 2 < self.center[0] else 1
            label = self.create_text(ax - 5 if side < 0 else bx + 5, (ay + by) / 2, text=port['name'], fill='#FFFFFF', font=fonts['small'],
                                     anchor='e' if side < 0 else 'w', tags=('pin_name',))
            box = self.bbox(label)
            if any(box[0] < o[2] and o[0] < box[2] and box[1] < o[3] and o[1] < box[3] for o in boxes):
                self.delete(label)                   # names appear as zooming in makes room
            else:
                boxes.append(box)
        x = 14
        for name, color in self.colors.items():
            self.create_rectangle(x, 12, x + 10, 22, fill=color, outline='')
            text = self.create_text(x + 15, 17, text=name, anchor='w', fill=fw.TEXT, font=fonts['small'])
            x = self.bbox(text)[2] + 14
        if self.note:
            self.create_text(width - 14, 17, anchor='e', text=self.note, fill=fw.WARN, font=fonts['small'])
        scale = self._scale()
        step = max((n * 10 ** e for e in range(-2, 4) for n in (1, 2, 5) if n * 10 ** e * scale <= 130), default=1)
        self.create_line(14, height - 14, 14 + step * scale, height - 14, fill=fw.DIM, width=2)
        self.create_text(20 + step * scale, height - 14, anchor='w', text='%g µm' % step, fill=fw.DIM, font=fonts['small'])


class PassiveTopPage(ttk.Frame):
    """``library()``: the bound library's public record or None; ``emx_files()``: process file, layer map and program from
    the EM settings; ``export()``: opens the export window; ``bind(name, workspace, cds_lib)``: loads a library."""

    def __init__(self, parent, library, emx_files=dict, export=None, bind=None):
        ttk.Frame.__init__(self, parent)
        self.get_library, self.get_emx_files, self.open_export, self.bind_library = library, emx_files, export, bind
        self.interface = self.profile = self.profile_path = self.run_dir = self.process = None
        self.data = self.result = self.given = None            # ``given``: the interface as read, ``data``: with candidates
        self.candidates = {}                                  # magnet -> (result, changes)
        self.results = queue.Queue()
        self.request = 0
        self.reading = False
        self.stopping = False
        self._close = None
        self._shown_library = None
        self._cell_given, self._naming = '', False
        self.closed = False
        self._build()
        self._after = self.after(200, self._poll)

    # ------------------------------------------------------------------------------------------------ widgets
    def _build(self):
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self, padding=(16, 12, 16, 8))
        bar.grid(row=0, column=0, columnspan=2, sticky='ew')
        bar.columnconfigure(2, weight=1)
        self.open_button = ttk.Button(bar, text='Open interface…', command=self.choose_interface)
        self.open_button.grid(row=0, column=0)
        ui_kit.Tooltip(self.open_button, 'An interface file (vco.interface.v1), as the layout generator writes it: magnetics, legs, rings, keep-outs.')
        self.profile_button = ttk.Button(bar, text='Open profile…', style='Bar.TButton', command=self.choose_profile)
        self.profile_button.grid(row=0, column=1, padx=(8, 12))
        ui_kit.Tooltip(self.profile_button, 'A run profile (flux.flow.profile.v1): interface, library, EMX settings and results folder in one file.')
        self.source_text = tk.StringVar(master=self, value='No interface open')
        self.source_label = ttk.Label(bar, textvariable=self.source_text, style='Muted.TLabel')
        self.source_label.grid(row=0, column=2, sticky='w')
        ui_kit.Tooltip(self.source_label, lambda: '\n'.join(filter(None, [self.interface and 'Interface: %s' % self.interface,
                                                                          self.profile_path and 'Profile: %s' % self.profile_path])))
        self.record_text = tk.StringVar(master=self, value='')
        self.record_label = ttk.Label(bar, textvariable=self.record_text)
        self.record_label.grid(row=0, column=3, sticky='e')
        self.record_help = ''
        ui_kit.Tooltip(self.record_label, lambda: self.record_help)

        left = ttk.Frame(self, width=384, padding=(16, 0, 0, 0))
        left.grid(row=1, column=0, sticky='nsew')
        left.grid_propagate(False)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(4, weight=1)
        self.magnets = self._table(left, (('name', 'Magnetic', 110), ('structure', 'Structure', 200)), 4)
        self.magnets.grid(row=0, column=0, sticky='ew')
        form = ttk.Frame(left, padding=(0, 12, 0, 8))
        form.grid(row=2, column=0, sticky='ew')
        taken = self.candidate_frame = ttk.Frame(left, padding=(0, 8, 0, 0))
        taken.grid(row=1, column=0, sticky='ew')
        taken.columnconfigure(0, weight=1)
        self.candidate_text = tk.StringVar(master=self, value='')
        ttk.Label(taken, textvariable=self.candidate_text, wraplength=290, justify='left', foreground=fw.accent('flux')).grid(row=0, column=0, sticky='w')
        self.undo_button = ttk.Button(taken, text='Undo', style='Small.TButton', command=self.drop_candidates)
        self.undo_button.grid(row=0, column=1, sticky='ne')
        ui_kit.Tooltip(self.undo_button, 'Back to the coils of the interface file.')
        taken.grid_remove()
        form.columnconfigure(1, weight=1)
        self.task = tk.StringVar(master=self, value='check')
        ui_kit.Segmented(form, self.task, TASKS, command=self._show_task).grid(row=0, column=0, columnspan=4, sticky='ew', pady=(0, 8))
        self.target_text = tk.StringVar(master=self, value='')
        ttk.Label(form, textvariable=self.target_text, style='Muted.TLabel', wraplength=350, justify='left').grid(
            row=1, column=0, columnspan=4, sticky='w', pady=(0, 6))
        self.values, self.emx_widgets = {}, []
        for row, (key, label, help) in enumerate((
                ('f_min_hz', 'From', 'Lowest frequency at which the S-parameters must be right.'),
                ('f0_hz', 'Operating', 'Operating frequency: inductance, Q and coupling are checked here.'),
                ('f_max_hz', 'To', 'Highest frequency at which the S-parameters must be right.')), 2):
            self.values[key] = tk.StringVar(master=self)
            before = set(form.winfo_children())
            ui_kit.form_row(form, row, label, lambda parent, v=self.values[key]: ttk.Entry(parent, textvariable=v, width=10), 'GHz', help)
            self.emx_widgets += [w for w in form.winfo_children() if w not in before]
        self.quick = tk.BooleanVar(master=self, value=False)
        quick = ttk.Checkbutton(form, text='Quick: a first look, no EM record', variable=self.quick)
        quick.grid(row=5, column=0, columnspan=4, sticky='w', pady=(4, 0))
        ui_kit.Tooltip(quick, 'Coarse mesh and few frequencies.  The result is not stored in the interface.')
        self.emx_widgets.append(quick)
        self.solver_text = tk.StringVar(master=self, value='')
        self.solver_label = ttk.Label(form, textvariable=self.solver_text, style='Muted.TLabel', wraplength=350, justify='left')
        self.solver_label.grid(row=6, column=0, columnspan=4, sticky='w', pady=(4, 0))
        ui_kit.Tooltip(self.solver_label, lambda: '\n'.join('%s: %s' % row for row in self._solver_rows()))
        self.emx_widgets.append(self.solver_label)
        self.output = tk.StringVar(master=self, value='')
        ttk.Label(form, text='Results').grid(row=7, column=0, sticky='w', padx=(0, 12), pady=(8, 0))
        ttk.Entry(form, textvariable=self.output).grid(row=7, column=1, sticky='ew', pady=(8, 0))
        ttk.Button(form, text='…', width=3, style='Small.TButton', command=self.choose_output).grid(row=7, column=2, columnspan=2, padx=(6, 0), pady=(8, 0))
        self.cell = tk.StringVar(master=self, value='')
        self.cell_label = ttk.Label(form, text='Cell')
        self.cell_label.grid(row=8, column=0, sticky='w', padx=(0, 12), pady=(8, 0))
        self.cell_entry = ttk.Entry(form, textvariable=self.cell)
        self.cell_entry.grid(row=8, column=1, sticky='ew', pady=(8, 0))
        ui_kit.Tooltip(self.cell_entry, 'Name of the layout cell the run writes.  Existing cells are never overwritten.')
        self.cell_note = tk.StringVar(master=self, value='')
        self.cell_note_label = ttk.Label(form, textvariable=self.cell_note, wraplength=350, justify='left', foreground=fw.WARN)
        self.cell_note_label.grid(row=9, column=0, columnspan=4, sticky='w')
        self.cell.trace_add('write', lambda *_: self._cell_typed())
        self.stages = self._table(left, (('stage', 'Step', 210), ('state', '', 100)), len(flux_flow.StatusFile.STAGES))
        self.stages.grid(row=3, column=0, sticky='ew')
        for ident, label in flux_flow.StatusFile.STAGES:
            self.stages.insert('', 'end', iid=ident, values=(label, ''))

        right = ttk.Frame(self, padding=(16, 0, 16, 0))
        right.grid(row=1, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self.view = LayoutView(right)
        self.view.grid(row=0, column=0, sticky='nsew')
        self.messages = ui_kit.text_box(right, height=5, wrap='word', font=ui_kit.fonts(self)['small'])
        self.messages.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        self.messages.tag_configure('error', foreground=fw.ERR)
        self.messages.tag_configure('warning', foreground=fw.WARN)
        self.messages.configure(state='disabled')

        foot = ttk.Frame(self, padding=(16, 10, 16, 12))
        foot.grid(row=2, column=0, columnspan=2, sticky='ew')
        foot.columnconfigure(0, weight=1)
        self.status = tk.StringVar(master=self, value='Open an interface to start.')
        self.chip = fw.StatusChip(foot, bg=fw.PANEL)
        self.chip.grid(row=0, column=0, sticky='w')
        ui_kit.Tooltip(self.chip, self.status.get)
        ui_kit.bind_status(self.status, self.chip, lambda: self.reading or self.is_running)
        self.log_button = ttk.Button(foot, text='Log', style='Bar.TButton', command=self.show_log)
        self.log_button.grid(row=0, column=1)
        self.export_button = ttk.Button(foot, text='Export…', command=lambda: self.open_export and self.open_export())
        self.export_button.grid(row=0, column=2, padx=(12, 0))
        ui_kit.Tooltip(self.export_button, 'Files of the finished run for the next tool: interface, S-parameters with ports, GDS.')
        self.stop_button = ttk.Button(foot, text='Stop', command=self.stop)
        self.stop_button.grid(row=0, column=3, padx=(12, 0))
        self.start_button = ttk.Button(foot, text='Start', style='Primary.TButton', command=self.start)
        self.start_button.grid(row=0, column=4, padx=(12, 0))
        ui_kit.Tooltip(self.start_button, self.block_reason)
        self._show_task()
        self.view.show(None, message='Open an interface file to see its passives.')

    @staticmethod
    def _table(parent, columns, height):
        tree = ttk.Treeview(parent, columns=[key for key, _t, _w in columns], show='headings', height=height, selectmode='none')
        for key, title, width in columns:
            tree.heading(key, text=title, anchor='w')
            tree.column(key, width=width, minwidth=60, stretch=True)
        tree.tag_configure('bad', foreground=fw.ERR)
        tree.tag_configure('good', foreground=fw.OK)
        return tree

    def _solver_rows(self):
        return solver_rows(self.profile, self.get_emx_files())

    def _show_solver(self):
        """The solver settings of the run in short; all of them are in the tooltip."""
        rows = self._solver_rows()
        lines = ['%s: %s' % (name, os.path.basename(value) if name == 'Process file' else value) for name, value in rows[:2]]
        if rows[2:]:
            lines.append(' · '.join('%s %s' % (name.lower(), value) for name, value in rows[2:]))
        self.solver_text.set('\n'.join(lines))

    def _show_task(self):
        self._show_solver()
        for widget in self.emx_widgets:
            widget.grid() if self.task.get() == 'solve' else widget.grid_remove()
        for widget in (self.cell_label, self.cell_entry, self.cell_note_label):
            widget.grid() if self.task.get() != 'check' else widget.grid_remove()
        self._controls()

    # ------------------------------------------------------------------------------------------------ cell name
    def _cell_typed(self):
        if not self._naming:
            self.cell_note.set('')
        if hasattr(self, 'start_button'):
            self._controls()

    def _name_cell(self):
        """The interface's cell name, or the next free one when the library has it already."""
        data = self.given or {}
        name = (data.get('passive') or {}).get('cell') or ((data.get('top') or {}).get('cell', 'TOP') + '_PASSIVE')
        self._cell_given, library = name, self.library()
        free = free_cell(library, name) if library and not library.get('offline') else name
        self._naming = True
        self.cell.set(free)
        self._naming = False
        self.cell_note.set('' if free == name else '%s is already in library %s; %s is free.' % (name, library['name'], free))

    # ------------------------------------------------------------------------------------------------ EM results as coils
    def use_candidate(self, row):
        """Ask which magnet takes the coil of this EM result and show what changes."""
        if self.is_running:
            self.status.set('A run is in progress.')
            return None
        if self.data is None:
            self.status.set('Open the interface that takes the coil.')
            self.choose_interface()
        if self.data is None:
            return None
        import interface_candidate
        design = row.get('design') or {}
        names = interface_candidate.magnets_for(self.data, design)
        problem = '' if names else 'The interface has no %s: nothing can take this coil.' % str(design.get('model')).replace('_', ' ')
        technology = None if problem else self._technology() or self._bound_technology()
        if not problem and technology is None:
            problem = 'Choose a library on the Layout page first: the coil is drawn with its technology.'
        if problem:
            self.status.set(problem)
            messagebox.showerror('Use result in Passive_TOP', problem, parent=self)
            return None

        def distance(name):
            magnet = next(m for m in self.data['passive']['magnets'] if m['name'] == name)
            old, new = (magnet.get('design') or {}).get('parameters') or magnet.get('params') or {}, design.get('parameters') or {}
            return sum(abs(old[k] - new[k]) / max(abs(old[k]), 1e-9) for k in ('inner_diameter', 'width', 'turns')
                       if isinstance(old.get(k), (int, float)) and isinstance(new.get(k), (int, float)))
        self.candidate_window = CandidateWindow(self, str(row.get('id')), design, sorted(names, key=distance), technology)
        return self.candidate_window

    def take_candidate(self, name, ident, data, changes):
        self.data = data
        self.candidates[name] = (ident, changes)
        self._show_candidates()
        self.refresh()

    def drop_candidates(self):
        if not self.is_running:
            self.data, self.candidates = self.given, {}
            self._show_candidates()
            self.refresh()

    def _show_candidates(self):
        lines = ['%s from result %s: %s' % (name, ident.split('_')[0], ', '.join('%s %s → %s' % (field_text(k), value_text(a), value_text(b)) for k, a, b in changes))
                 for name, (ident, changes) in self.candidates.items()]
        self.candidate_text.set('\n'.join(lines))
        self.candidate_frame.grid() if lines else self.candidate_frame.grid_remove()

    def _run_interface(self, folder):
        """The interface file of a run: the opened one, or a copy with the chosen coils and cell name in the run folder."""
        cell = self.cell.get().strip()
        renamed = self.task.get() != 'check' and cell and cell != self._cell_given
        if not self.candidates and not renamed:
            return self.interface
        data = copy.deepcopy(self.data)
        if renamed:
            data['passive']['cell'] = cell
        path = Path(folder) / 'interface.json'
        path.write_text(json.dumps(data, indent=1) + '\n', encoding='utf-8')
        return str(path)

    # ------------------------------------------------------------------------------------------------ what is open
    @property
    def is_running(self):
        return self.process is not None

    def library(self):
        """The library a run writes to: the opened profile's, else the one bound to the window."""
        native = (self.profile or {}).get('native')
        if native:
            return dict(name=native.get('library'), workspace=native.get('workspace'), cds_lib=native.get('cds_lib'), profile=True)
        found = self.get_library() or None
        return found if found and found.get('available') else None

    def block_reason(self):
        """Why Start is off, or '' (its hover text)."""
        if self.is_running:
            return 'A run is in progress.'
        if self.data is None:
            return 'Open an interface first.'
        library = self.library()
        if library is None and not (self.profile or {}).get('technology'):
            return 'Choose a library or open a technology file on the Layout page.'
        if self.task.get() != 'check' and (library is None or library.get('offline')):
            return 'Drawing needs a Cadence library; the technology in use comes from a file.'
        if self.task.get() != 'check':
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', self.cell.get().strip()):
                return 'The cell name takes letters, digits and _ only.'
            return cell_problem(library, self.cell.get().strip(), self.task.get() == 'solve')
        return ''

    def _controls(self):
        library = self.library()
        if library is None:
            text = 'Technology file of the profile' if (self.profile or {}).get('technology') else 'No library chosen (Layout page)'
        elif library.get('offline'):
            text = 'Technology file: ' + library['name']
        else:
            text = 'Library %s%s' % (library['name'], ' (from the profile)' if library.get('profile') else '')
        reason = self.block_reason()
        if reason and 'already in library' in reason:
            self.cell_note.set(reason)
        self.target_text.set(text)
        self.start_button.configure(state='disabled' if self.block_reason() else 'normal')
        self.stop_button.grid() if self.is_running else self.stop_button.grid_remove()
        for button in (self.open_button, self.profile_button):
            button.configure(state='disabled' if self.is_running else 'normal')
        self.log_button.configure(state='normal' if self.run_dir else 'disabled')

    def choose_interface(self):
        path = filedialog.askopenfilename(parent=self, title='Open an interface file', filetypes=[('Interface', '*.json'), ('All files', '*')])
        if path:
            self.open_interface(path)

    def choose_profile(self):
        path = filedialog.askopenfilename(parent=self, title='Open a run profile', filetypes=[('Run profile', '*.json *.yaml *.yml'), ('All files', '*')])
        if path:
            self.open_profile(path)

    def choose_output(self):
        path = filedialog.askdirectory(parent=self, title='Results folder', initialdir=str(Path(self.output.get() or '.').parent))
        if path:
            self.output.set(str(Path(path) / 'passive_top'))

    def open_interface(self, path, profile=None, profile_path=None):
        """Read an interface file and show its Passive_TOP.  False (with a message) when it is none."""
        if self.is_running:
            return False
        try:
            data = read_interface(path)
        except (OSError, ValueError) as exc:
            self.status.set('Interface not opened: %s' % exc)
            messagebox.showerror('Cannot open the interface', str(exc), parent=self)
            return False
        self.interface, self.data, self.given, self.candidates = str(Path(path).resolve()), data, data, {}
        self._show_candidates()
        self.profile, self.profile_path, self.run_dir = profile, profile_path, None
        self.source_text.set(Path(path).name + ('  ·  profile ' + Path(profile_path).name if profile_path else ''))
        self.output.set(str((profile or {}).get('out_dir') or Path(self.interface).parent / 'passive_top'))
        spec = ((profile or {}).get('emx') or {}).get('em_spec') or (data.get('passive') or {}).get('em_spec') or {}
        for key, var in self.values.items():
            var.set('%g' % (spec[key] / 1e9) if isinstance(spec.get(key), (int, float)) else '')
        emx = (profile or {}).get('emx') or {}
        self.quick.set(bool(emx.get('quick')))
        if profile:
            self.task.set('check' if not profile.get('native') else 'draw' if emx.get('mode') == 'none' else 'solve')
        for ident in self.stages.get_children():
            self.stages.set(ident, 'state', '')
            self.stages.item(ident, tags=())
        native = (profile or {}).get('native') or {}
        if native and not native.get('create_library') and not self.get_library() and self.bind_library:
            workspace = native['workspace']
            self.bind_library(native['library'], workspace, native.get('cds_lib') or str(Path(workspace) / 'cds.lib'))
        self._name_cell()
        self._show_task()
        self.refresh()
        return True

    def open_profile(self, path):
        """Open a flow profile: its interface, library, EMX settings and results folder."""
        if self.is_running:
            return False
        try:
            profile, problems = flux_flow.normalize_profile(flux_flow.read_profile(path), str(Path(path).resolve().parent))
            if problems:
                raise ValueError('\n'.join(row['message'] for row in problems))
        except (OSError, ValueError) as exc:
            self.status.set('Profile not opened: %s' % exc)
            messagebox.showerror('Cannot open the profile', str(exc), parent=self)
            return False
        return self.open_interface(profile['interface'], profile, str(Path(path).resolve()))

    # ------------------------------------------------------------------------------------------------ picture
    def _technology(self):
        """(technology, note): of the opened profile, else of the library bound to the window."""
        given = (self.profile or {}).get('technology')
        if given:
            return flux_flow._resolve_technology(given)
        import backend
        library, native = self.get_library() or {}, (self.profile or {}).get('native') or {}
        if not library.get('available') or native and native.get('library') != library.get('name'):
            return None                             # never the picture of another library than the run's
        return (backend.LIBRARIES.get(library['name']) or {}).get('_tech')

    def _bound_technology(self):
        """The window's library, for sizes only."""
        import backend
        return (backend.LIBRARIES.get((self.get_library() or {}).get('name')) or {}).get('_tech')

    def refresh(self):
        """Assemble the open interface with the technology in use (in a thread) and judge its EM record."""
        if self.data is None or self.is_running:
            self._controls()
            return
        self.request += 1
        self._shown_library = (self.get_library() or {}).get('name')
        self.reading = True
        self.status.set('Assembling Passive_TOP…')
        threading.Thread(target=self._assemble, args=(self.request, copy.deepcopy(self.data)), daemon=True).start()
        self._controls()

    def _assemble(self, request, data):
        out = {}
        try:
            import flux_api
            out['record'] = flux_api.em_status(data)
            out['technology'] = self._technology()
            if out['technology'] is not None:
                out['result'] = flux_api.passive_assemble_interface(data, out['technology'])
                out['picture'] = (out['result'].get('geometry') or {})
                if not out['picture'].get('polygons'):               # its errors stop the drawing: the coils alone still show
                    out['picture'] = flux_api.passive_assemble_interface(data, out['technology'], legs=False).get('geometry') or {}
        except Exception as exc:                    # noqa: BLE001 - shown on the page
            out['error'] = str(exc) or type(exc).__name__
        self.results.put((request, out))

    def _show(self, out):
        self.reading = False
        result = self.result = out.get('result')
        record = out.get('record') or {}
        state = record.get('status')
        self.record_text.set(RECORD.get(state, ''))
        self.record_label.configure(foreground={'fresh': fw.OK, 'stale': fw.WARN}.get(state, fw.DIM))
        self.record_help = '\n'.join(row['message'] for row in record.get('reasons') or []) or 'The EM result stored in the interface matches it.'
        self.magnets.delete(*self.magnets.get_children())
        import passive_registry
        import structures
        for magnet in (self.data.get('passive') or {}).get('magnets') or []:
            name = magnet.get('structure') or (magnet.get('design') or {}).get('model') or '?'
            known = name in passive_registry.STRUCTURE_DATA
            taken = self.candidates.get(magnet.get('name'))
            self.magnets.insert('', 'end', values=(magnet.get('name'), (name if known else name + ' (missing pack)') + (' · ' + taken[0].split('_')[0] if taken else '')), tags=() if known else ('bad',))
            if not known:
                out.setdefault('missing', []).append(structures.missing_pack(name))
        rows = [('error', text) for text in dict.fromkeys(out.get('missing') or [])]
        if out.get('error'):
            rows.append(('error', out['error']))
        for kind in ('errors', 'warnings'):
            rows += [(kind[:-1], row.get('message') or row.get('code')) for row in (result or {}).get(kind) or []]
        self._messages(rows)
        geometry = out.get('picture')
        orders = {row['name']: row.get('order', 0) for row in (out.get('technology') or {}).get('layers', [])}
        if geometry and geometry.get('polygons'):
            self.view.show(geometry, orders, note='' if (result or {}).get('ok') else 'Not a valid Passive_TOP; see below')
        else:
            self.view.show(None, message=('The profile uses library %s; load it on the Layout page to see the layout.' % self.library()['name'] if (self.library() or {}).get('profile')
                                          else 'Choose a library on the Layout page to see the layout.') if out.get('technology') is None and not out.get('error')
                           else 'This interface cannot be assembled here; the reasons are below.')
        if self.is_running:
            return
        if result is None:
            self.status.set('Interface read, not assembled.' if not rows else 'Not assembled: ' + rows[0][1])
        else:
            count = len(result.get('warnings') or [])
            self.status.set('Passive_TOP assembled%s.' % (', %d warning%s' % (count, '' if count == 1 else 's') if count else '') if result.get('ok') else
                            'Passive_TOP has errors: see the list.')
        self._controls()

    def _messages(self, rows):
        self.messages.configure(state='normal')
        self.messages.delete('1.0', 'end')
        for kind, text in dict.fromkeys(rows):
            self.messages.insert('end', '%s\n' % text, kind)
        self.messages.configure(state='disabled')

    # ------------------------------------------------------------------------------------------------ run
    def _em_spec(self):
        spec = {}
        for key, var in self.values.items():
            try:
                spec[key] = float(var.get()) * 1e9
            except ValueError:
                spec[key] = math.nan
        low, middle, high = (spec[key] for key in ('f_min_hz', 'f0_hz', 'f_max_hz'))
        if not 0 < low <= middle <= high < math.inf:
            raise ValueError('Give the three frequencies in GHz: from ≤ operating ≤ to.')
        return spec

    def start(self):
        reason = self.block_reason()
        if reason:
            self.status.set(reason)
            return False
        task = self.task.get()
        try:
            spec = self._em_spec() if task == 'solve' else None
            if not self.output.get().strip():
                raise ValueError('Choose a results folder.')
            folder = fresh_folder(Path(self.output.get().strip()).expanduser().resolve())
            folder.mkdir(parents=True, exist_ok=True)
            technology = None
            if task == 'check':
                technology = self._technology()
                if technology is None:
                    raise ValueError('The technology is not loaded; choose the library %s on the Layout page.' % ((self.library() or {}).get('name') or ''))
                (folder / 'technology.json').write_text(json.dumps(dict(schema=flux_flow.SNAPSHOT, _tech=technology), default=str), encoding='utf-8')
                technology = str(folder / 'technology.json')
            library = self.library()
            profile = flow_profile(self._run_interface(folder), folder, task, None if (library or {}).get('profile') else library, technology, spec,
                                   self.quick.get(), self.get_emx_files() if task == 'solve' else None, self.profile)
            path = folder / 'profile.json'
            path.write_text(json.dumps(profile, indent=2, allow_nan=False) + '\n', encoding='utf-8')
            with open(str(folder / 'flow.log'), 'wb') as log:
                self.process = subprocess.Popen([sys.executable, '-B', str(ROOT / 'flux_cli.py'), 'flow', '--profile', str(path)],
                                                cwd=str(folder), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                                start_new_session=True)
        except (OSError, TypeError, ValueError) as exc:
            self.status.set('Not started: %s' % exc)
            messagebox.showerror('Cannot start', str(exc), parent=self)
            return False
        self.run_dir, self.stopping = str(folder), False
        self.output.set(str(folder))
        self.status.set('Running in %s' % folder)
        self._controls()
        return True

    def stop(self):
        """Ask the run to stop: it stops the programs it started itself and writes its final status."""
        if self.is_running and not self.stopping:
            self.stopping = True
            self.stop_button.configure(state='disabled')
            self.status.set('Stopping…')
            try:
                self.process.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass

    def request_close(self, callback):
        self._close = callback
        if self.is_running:
            self.stop()
        else:
            self._close = None
            callback()

    def _read_status(self):
        try:
            return json.loads((Path(self.run_dir) / 'status.json').read_text(encoding='utf-8'))
        except (OSError, TypeError, ValueError):
            return None

    def _show_stages(self, status):
        for row in (status or {}).get('stages') or []:
            if self.stages.exists(row['id']):
                state = row.get('state', 'pending')
                self.stages.set(row['id'], 'state', '' if state == 'pending' else state)
                self.stages.item(row['id'], tags=dict(done=('good',), failed=('bad',), cancelled=('bad',)).get(state, ()))

    def _poll(self):
        if self.closed:
            return
        try:
            self._drain()
        finally:
            if not self.closed:
                self._after = self.after(300, self._poll)

    def _drain(self):
        while True:
            try:
                request, out = self.results.get_nowait()
            except queue.Empty:
                break
            if request == self.request:
                self._show(out)
        if self.process is not None:
            code = self.process.poll()
            status = self._read_status()
            self._show_stages(status)
            if code is None:
                if status and not self.stopping:
                    self.status.set('Running: %s' % (status.get('message') or status.get('state')))
                return
            self.process = None
            self._finished(code, status)

    def _finished(self, code, status):
        self.stop_button.configure(state='normal')
        rows = [(kind[:-1], row.get('message') or row.get('code')) for kind in ('errors', 'warnings') for row in (status or {}).get(kind) or []
                if not (row.get('code') == 'oa_not_written' and self.task.get() == 'check')]             # that is what a check is
        if status is None:                          # it did not get as far as a status file
            try:
                text = (Path(self.run_dir) / 'flow.log').read_text(encoding='utf-8', errors='replace').strip()
            except OSError:
                text = ''
            rows = [('error', text[-1500:] or 'The run ended with exit code %s.' % code)]
        self._messages(rows)
        if code == 0:
            written = ((status or {}).get('outputs') or {}).get('interface')
            done = {'check': 'Check passed', 'draw': 'Layout written', 'solve': 'Simulated'}.get(self.task.get(), 'Done')
            self.status.set('%s: %s' % (done, self.run_dir))
            if self.task.get() == 'solve' and written and os.path.isfile(written):
                try:
                    import flux_api
                    self.record_text.set(RECORD.get(flux_api.em_status(written).get('status'), '') + ' (this run)')
                except (OSError, ValueError):
                    pass
        else:
            first = next((text for kind, text in rows if kind == 'error'), 'exit code %s' % code)
            self.status.set('Stopped.' if code == flux_flow.EXIT_CANCELLED else 'Run failed: %s' % first.splitlines()[-1])
        self._controls()
        if self._close:
            callback, self._close = self._close, None
            callback()

    def show_log(self):
        if self.run_dir:
            from log_viewer import LogViewer
            return LogViewer(self, str(Path(self.run_dir) / 'flow.log'), 'Passive_TOP run', follow=self.is_running)

    def shown(self):
        """The page came to the front: another library since the last picture gives a new one."""
        if self.data is not None and not self.is_running and (self.get_library() or {}).get('name') != self._shown_library:
            self.refresh()
        self._controls()

    def destroy(self):
        self.closed = True
        try:
            self.after_cancel(self._after)
        except tk.TclError:
            pass
        ttk.Frame.destroy(self)
