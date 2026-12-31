"""Read-only text window for Flux logs: scroll, search, refresh (also while the run is going), copy the path.

Used by the EMX page for the solver log, ``flux_run.log`` and the other files under a candidate's ``logs/``.  The
window only reads: nothing here writes or edits the file.  Also ``show_folder``: a small dialog with a folder path
that can be copied and, when a file manager is available, opened.
"""
import os
import shutil
import subprocess
import tkinter as tk
from tkinter import ttk

from _vendor.vco_shared.uikit import fieldwork_tk as fw
import ui_kit

MAX_BYTES = 4 * 1024 * 1024      # a larger file shows its last 4 MB (the end is what a running job adds to)
FOLLOW_MS = 2000


def read_tail(path, limit=MAX_BYTES):
    """(text, note): the file's text (last ``limit`` bytes when larger), or a message when it cannot be read."""
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        return '', 'Not available yet: {} ({})'.format(path, exc.strerror or exc)
    try:
        with open(path, 'rb') as handle:
            if size > limit:
                handle.seek(size - limit)
                handle.readline()                      # start at a line boundary
            data = handle.read()
    except OSError as exc:
        return '', 'Cannot read {}: {}'.format(path, exc.strerror or exc)
    note = '(showing the last {} MB of {} bytes)'.format(limit // (1024 * 1024), size) if size > limit else ''
    return data.decode('utf-8', 'replace'), note


class LogViewer(tk.Toplevel):
    def __init__(self, parent, path, title=None, focus=None, follow=False):
        tk.Toplevel.__init__(self, parent, bg=fw.PANEL)
        self.path = str(path)
        self.title(title or ('Log - ' + self.path))
        self.geometry('900x560')
        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)
        self._after = None
        self._matches = []
        self._current = -1
        self.focus_text = focus
        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, columnspan=2, sticky='ew', padx=14, pady=(12, 8))
        bar.columnconfigure(4, weight=1)
        ttk.Label(bar, text='Find').grid(row=0, column=0)
        self.query = tk.StringVar()
        self.entry = ttk.Entry(bar, textvariable=self.query, width=24)
        self.entry.grid(row=0, column=1, sticky='w', padx=8)
        ttk.Button(bar, text='Next', style='Small.TButton', command=lambda: self.find(forward=True)).grid(row=0, column=2)
        ttk.Button(bar, text='Previous', style='Small.TButton', command=lambda: self.find(forward=False)).grid(row=0, column=3, padx=(4, 12))
        self.status = tk.StringVar(value='')
        ttk.Label(bar, textvariable=self.status, style='Muted.TLabel').grid(row=0, column=4, sticky='w')
        ttk.Button(bar, text='Refresh', style='Small.TButton', command=self.refresh).grid(row=0, column=5, padx=(0, 12))
        self.follow = tk.BooleanVar(value=follow)
        ttk.Checkbutton(bar, text='Auto refresh', variable=self.follow, command=self._schedule).grid(row=0, column=6)
        ttk.Button(bar, text='Copy path', style='Small.TButton', command=self.copy_path).grid(row=0, column=7, padx=(12, 0))
        self.text = ui_kit.text_box(self, wrap='none', undo=False)
        self.text.grid(row=1, column=0, sticky='nsew', padx=(14, 0))
        vs = ttk.Scrollbar(self, command=self.text.yview)
        vs.grid(row=1, column=1, sticky='ns', padx=(0, 8))
        hs = ttk.Scrollbar(self, orient='horizontal', command=self.text.xview)
        hs.grid(row=2, column=0, sticky='ew', padx=(14, 0))
        self.text.configure(yscrollcommand=vs.set, xscrollcommand=hs.set, state='disabled')
        self.text.tag_configure('hit', background=ui_kit.TINT, foreground=fw.TEXT)
        self.text.tag_configure('current', background=ui_kit.ACCENT, foreground=fw.INK)
        self.text.tag_configure('error', foreground=fw.ERR)
        self.text.tag_configure('warning', foreground=fw.WARN)
        self.path_label = ttk.Label(self, text=self.path, style='Muted.TLabel')
        self.path_label.grid(row=3, column=0, columnspan=2, sticky='w', padx=14, pady=(6, 10))
        self.entry.bind('<Return>', lambda e: self.find(forward=True))
        self.entry.bind('<Shift-Return>', lambda e: self.find(forward=False))
        self.bind('<Control-f>', lambda e: (self.entry.focus_set(), 'break')[1])
        self.bind('<F5>', lambda e: self.refresh())
        self.bind('<Escape>', lambda e: self.destroy())
        self.query.trace_add('write', lambda *a: self._highlight())
        self.refresh(initial=True)
        self._schedule()

    # ---- content -------------------------------------------------------------------------------------------

    def content(self):
        return self.text.get('1.0', 'end-1c')

    def refresh(self, initial=False):
        body, note = read_tail(self.path)
        at_end = self.text.yview()[1] >= 0.999
        top = self.text.yview()[0]
        self.text.configure(state='normal')
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', body if body or not note else note)
        for index, line in enumerate(body.splitlines(), 1):
            if ' ERROR ' in line[:40] or line.startswith('ERROR'):
                self.text.tag_add('error', '%d.0' % index, '%d.end' % index)
            elif ' WARNING ' in line[:44]:
                self.text.tag_add('warning', '%d.0' % index, '%d.end' % index)
        self.text.configure(state='disabled')
        self.status.set(note or ('%d lines' % (body.count('\n') + (1 if body and not body.endswith('\n') else 0))))
        self._highlight()
        if initial and self.focus_text:
            self.query.set(self.focus_text)
            self.find(forward=True)
        elif at_end:
            self.text.see('end')
        else:
            self.text.yview_moveto(top)

    def _schedule(self):
        if self._after:
            self.after_cancel(self._after)
            self._after = None
        if self.follow.get():
            self._after = self.after(FOLLOW_MS, self._tick)

    def _tick(self):
        self._after = None
        if self.winfo_exists() and self.follow.get():
            self.refresh()
            self._schedule()

    def destroy(self):
        if self._after:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        tk.Toplevel.destroy(self)

    # ---- search --------------------------------------------------------------------------------------------

    def _highlight(self):
        self.text.tag_remove('hit', '1.0', 'end')
        self.text.tag_remove('current', '1.0', 'end')
        self._matches = []
        self._current = -1
        needle = self.query.get()
        if not needle:
            return
        start = '1.0'
        while True:
            hit = self.text.search(needle, start, stopindex='end', nocase=True)
            if not hit:
                break
            end = '%s+%dc' % (hit, len(needle))
            self.text.tag_add('hit', hit, end)
            self._matches.append(hit)
            start = end
        self.status.set('%d match(es)' % len(self._matches) if self._matches else 'no match')

    def find(self, forward=True):
        if not self._matches:
            self._highlight()
        if not self._matches:
            return False
        self._current = (self._current + (1 if forward else -1)) % len(self._matches)
        hit = self._matches[self._current]
        self.text.tag_remove('current', '1.0', 'end')
        self.text.tag_add('current', hit, '%s+%dc' % (hit, len(self.query.get())))
        self.text.see(hit)
        self.status.set('match %d of %d' % (self._current + 1, len(self._matches)))
        return True

    def copy_path(self):
        self.clipboard_clear()
        self.clipboard_append(self.path)


def folder_opener():
    """Command that opens a folder in a file manager on this host, or None."""
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        return None
    for name in ('xdg-open', 'gio', 'nautilus', 'dolphin', 'thunar', 'pcmanfm'):
        found = shutil.which(name)
        if found:
            return [found, 'open'] if name == 'gio' else [found]
    return None


def show_folder(parent, path):
    """Dialog with the folder path (selectable, copyable); the file manager opens when one is available."""
    window, body = ui_kit.window(parent, 'Run folder')
    body.columnconfigure(0, weight=1)
    value = tk.StringVar(value=str(path))
    entry = ttk.Entry(body, textvariable=value, width=80, state='readonly')
    entry.grid(row=1, column=0, sticky='ew', pady=3)
    opener = folder_opener()
    note = tk.StringVar(value='' if os.path.isdir(str(path)) else 'The folder does not exist (any more).')
    ttk.Label(body, textvariable=note, style='Muted.TLabel').grid(row=2, column=0, sticky='w')

    def copy():
        window.clipboard_clear()
        window.clipboard_append(str(path))
        note.set('Path copied.')

    def open_it():
        if not opener or not os.path.isdir(str(path)):
            note.set('No file manager available here; the path is shown above.')
            return
        try:
            subprocess.Popen(opener + [str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            note.set('Opened with ' + os.path.basename(opener[0]) + '.')
        except OSError as exc:
            note.set('Could not open: {}'.format(exc))

    buttons = ttk.Frame(body)
    buttons.grid(row=3, column=0, sticky='e', pady=(12, 0))
    ttk.Button(buttons, text='Copy path', command=copy).pack(side='left', padx=2)
    ttk.Button(buttons, text='Open in file manager', command=open_it, state='normal' if opener else 'disabled').pack(side='left', padx=2)
    ttk.Button(buttons, text='Close', style='Primary.TButton', command=window.destroy).pack(side='left', padx=(6, 0))
    ui_kit.show(window, parent)
    window.opener = opener
    window.path_value = value
    window.note = note
    window.open_it = open_it
    window.copy = copy
    if opener and os.path.isdir(str(path)):
        open_it()
    return window
