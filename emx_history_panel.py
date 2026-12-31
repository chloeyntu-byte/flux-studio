"""The History group at the bottom of the EM settings: past runs, newest first, to load or delete."""
import os
import time
import tkinter as tk
from tkinter import ttk

import ui_kit

MODES = dict(single='Single run', sweep='Sweep', optimize='Optimize')


def when_text(line):
    created = line.get('created')
    if not created:
        return ''
    moment = time.localtime(created)
    return time.strftime('%m-%d %H:%M' if moment.tm_year == time.localtime().tm_year else '%Y-%m-%d', moment)


def run_text(line):
    mode = MODES.get(line.get('mode'), 'Run')
    total = (line.get('completed') or 0) + (line.get('other') or 0)
    return mode if line.get('mode') == 'single' or not total else '%s · %d' % (mode, total)


def detail_text(line):
    parts = [' / '.join(v for v in (line.get('library'), line.get('cell')) if v) or line.get('model') or line['id']]
    if line.get('parameters'):
        parts.append('Varied: ' + ', '.join(name.replace('_', ' ') for name in line['parameters']))
    counts = '%d completed' % (line.get('completed') or 0)
    if line.get('other'):
        counts += ', %d failed or cancelled' % line['other']
    parts.append(counts + ('  (no end record)' if line.get('status') in ('', 'unfinished') else ''))
    folder = line.get('folder')
    if folder and not os.path.isfile(os.path.join(folder, 'campaign.json')):
        parts.append('Its run folder is missing' + (': the stored table and curves can still be loaded.' if line.get('stored') else '.'))
    return '\n'.join(parts)


class HistoryPanel(ui_kit.Collapsible):
    def __init__(self, parent, load, delete):
        super().__init__(parent, 'History')
        self.lines, self.busy, self._load, self._delete = {}, False, load, delete
        body = self.body
        holder = ttk.Frame(body)
        holder.grid(row=0, column=0, sticky='ew')
        holder.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(holder, columns=('when', 'run', 'cell'), show='headings', selectmode='browse', height=8)
        for name, title, width, stretch in (('when', 'When', 92, False), ('run', 'Run', 104, False), ('cell', 'Cell', 150, True)):
            self.tree.heading(name, text=title, anchor='w')
            self.tree.column(name, width=width, stretch=stretch)
        self.tree.grid(row=0, column=0, sticky='ew')
        bar = ttk.Scrollbar(holder, command=self.tree.yview)
        bar.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=bar.set)
        self.note = tk.StringVar(value='')
        ttk.Label(body, textvariable=self.note, style='Note.TLabel', wraplength=350, justify='left').grid(row=1, column=0, sticky='w', pady=(6, 4))
        buttons = ttk.Frame(body)
        buttons.grid(row=2, column=0, sticky='w')
        self.load_button = ttk.Button(buttons, text='Load', command=self._load_selected)
        self.load_button.pack(side='left', padx=(0, 6))
        self.delete_button = ttk.Button(buttons, text='Delete', command=self._delete_selected)
        self.delete_button.pack(side='left')
        ui_kit.Tooltip(self.load_button, 'Show the table and charts of this run.  Your settings stay as they are.')
        ui_kit.Tooltip(self.delete_button, 'Remove this run from the history, with its run folder in the runtime folder.')
        self.tree.bind('<<TreeviewSelect>>', lambda _event: self._selection_changed())
        self.tree.bind('<Double-Button-1>', self._double_click)
        self.show([], 'No runs yet.')

    def selected(self):
        chosen = self.tree.selection()
        return self.lines.get(chosen[0]) if chosen else None

    def show(self, lines, empty='No runs yet.'):
        chosen, top = self.tree.selection(), self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        self.lines = {line['id']: line for line in lines}
        for line in lines:
            self.tree.insert('', 'end', iid=line['id'], values=(when_text(line), run_text(line), line.get('cell') or line.get('model') or ''))
        kept = [ident for ident in chosen if ident in self.lines]
        if kept:
            self.tree.selection_set(kept)
        self.tree.yview_moveto(top)
        self._empty = empty
        self._selection_changed()

    def set_busy(self, busy):
        if busy != self.busy:
            self.busy = busy
            self._selection_changed()

    def _selection_changed(self):
        line = self.selected()
        self.note.set(detail_text(line) if line else ('Select a run to load or delete it.' if self.lines else self._empty))
        self.load_button.state(['!disabled'] if line and not self.busy else ['disabled'])
        self.delete_button.state(['!disabled'] if line else ['disabled'])

    def _load_selected(self):
        if self.selected() and not self.busy:
            self._load(self.selected())

    def _delete_selected(self):
        if self.selected():
            self._delete(self.selected())

    def _double_click(self, event):
        if self.tree.identify_row(event.y):
            self._load_selected()
