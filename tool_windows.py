"""Two windows of the main menu: "Export…" (files for the next tool, flux_export) and "Packs…" (pack_store)."""
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from _vendor.vco_shared.uikit import fieldwork_tk as fw
import flux_export
import pack_store
import ui_kit

TOOL_NAMES = {'ds': 'Design Studio', 'fmp': 'model fitter', 'layout-gen': 'layout generator', 'rc-annot': 'RC annotation',
              'lrcopt': 'layout optimizer', 'user': 'any GDS viewer'}


class ExportWindow:
    """One list of everything that can be handed on; tick, choose a folder, export."""

    def __init__(self, parent, rows, folder='', done=None):
        self.rows, self.done = rows, done
        self.top, body = ui_kit.window(parent, 'Export', 'Files for the next tool')
        body.columnconfigure(1, weight=1)
        self.chosen = {}
        line = 0
        for row in rows:
            available = bool(row['files'])
            flag = self.chosen[row['id']] = tk.BooleanVar(master=self.top, value=available)
            box = ttk.Checkbutton(body, text=row['title'], variable=flag, command=self._update)
            box.grid(row=line, column=0, columnspan=3, sticky='w', pady=(10 if line else 0, 0))
            if not available:
                box.configure(state='disabled')
            names = ', '.join(name for _source, name in row['files'])
            text = '%s\n%s\nFor: %s' % (names, row['detail'], ', '.join(TOOL_NAMES[tool] for tool in row['tools'])) if available else row['detail']
            ttk.Label(body, text=text, style='Muted.TLabel', wraplength=560, justify='left').grid(row=line + 1, column=0, columnspan=3, sticky='w', padx=(26, 0))
            line += 2
        ttk.Label(body, text='Folder').grid(row=line, column=0, sticky='w', pady=(20, 0), padx=(0, 12))
        self.folder = tk.StringVar(master=self.top, value=folder)
        self.folder.trace_add('write', lambda *_: self._update())
        ttk.Entry(body, textvariable=self.folder, width=62).grid(row=line, column=1, sticky='ew', pady=(20, 0))
        ttk.Button(body, text='Browse…', command=self.browse).grid(row=line, column=2, padx=(8, 0), pady=(20, 0))
        self.note = tk.StringVar(master=self.top, value='')
        ttk.Label(body, textvariable=self.note, style='Muted.TLabel', wraplength=420, justify='left').grid(row=line + 1, column=0, columnspan=2, sticky='w', pady=(14, 0))
        self.button = ttk.Button(body, text='Export', style='Primary.TButton', command=self.export)
        self.button.grid(row=line + 1, column=2, sticky='e', pady=(14, 0))
        self._update()
        ui_kit.show(self.top, parent)

    def selected(self):
        return [row for row in self.rows if row['files'] and self.chosen[row['id']].get()]

    def _update(self):
        count = sum(len(row['files']) for row in self.selected())
        self.button.configure(state='normal' if count and self.folder.get().strip() else 'disabled')
        self.note.set('%d file%s' % (count, '' if count == 1 else 's') if count else 'Nothing selected')

    def browse(self):
        path = filedialog.askdirectory(parent=self.top, title='Export folder', initialdir=self.folder.get() or os.getcwd())
        if path:
            self.folder.set(path)

    def export(self):
        rows, folder = self.selected(), os.path.expanduser(self.folder.get().strip())
        replaced = flux_export.existing(rows, folder)
        if replaced and not messagebox.askyesno('Replace files', 'These files exist in the folder and will be replaced:\n\n%s' % '\n'.join(replaced), parent=self.top):
            return None
        try:
            files = flux_export.export(rows, folder)
        except (OSError, ValueError) as exc:
            self.note.set('Not exported: %s' % exc)
            messagebox.showerror('Export failed', str(exc), parent=self.top)
            return None
        self.note.set('%d file%s written to %s' % (len(files), '' if len(files) == 1 else 's', folder))
        if self.done:
            self.done(folder, files)
        return files


class PacksWindow:
    """List, install, remove and check packs.  A change counts after a restart of Flux: packs load once."""

    COLUMNS = (('id', 'Pack', 210), ('version', 'Version', 64), ('provides', 'Provides', 190), ('requires', 'Needs', 190), ('state', 'State', 210))

    def __init__(self, parent, root=pack_store.ROOT, status=None):
        self.root, self.status = root, status or (lambda text: None)
        self.top, body = ui_kit.window(parent, 'Packs', 'Structures and solvers added to Flux', geometry='940x420')
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(body, columns=[c[0] for c in self.COLUMNS], show='headings', selectmode='browse', height=8)
        for key, title, width in self.COLUMNS:
            self.tree.heading(key, text=title, anchor='w')
            self.tree.column(key, width=width, minwidth=60)
        for tag, color in (('bad', fw.ERR), ('good', fw.OK), ('quiet', fw.DIM)):
            self.tree.tag_configure(tag, foreground=color)
        self.tree.grid(row=0, column=0, sticky='nsew')
        self.tree.bind('<<TreeviewSelect>>', lambda _e: self._controls())
        self.note = tk.StringVar(master=self.top, value='')
        ttk.Label(body, textvariable=self.note, style='Muted.TLabel', wraplength=880, justify='left').grid(row=1, column=0, sticky='w', pady=(10, 0))
        bar = ttk.Frame(body)
        bar.grid(row=2, column=0, sticky='ew', pady=(12, 0))
        self.install_button = ttk.Button(bar, text='Install…', style='Primary.TButton', command=self.install)
        self.install_button.pack(side='left')
        self.remove_button = ttk.Button(bar, text='Remove', command=self.remove)
        self.remove_button.pack(side='left', padx=(8, 0))
        self.verify_button = ttk.Button(bar, text='Check all', command=self.verify)
        self.verify_button.pack(side='left', padx=(8, 0))
        ui_kit.Tooltip(self.verify_button, 'Compare the files with the checksums recorded at installation and load every pack in a separate process.')
        self.busy, self.rows, self.checked = False, {}, {}
        self.results = queue.Queue()
        self.reload()
        ui_kit.show(self.top, parent, size=(940, 420))

    def reload(self):
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        try:
            shown = pack_store.summary(self.root)
        except (OSError, ValueError) as exc:
            self.note.set(str(exc))
            shown = dict(packs=[], errors=[])
        for row in shown['packs']:
            own = row['kind'] in pack_store.KINDS
            errors = self.checked.get(row['id'], row['errors'])
            state = '; '.join(errors) if errors else 'part of Flux' if row['source'] == 'core' else 'for another tool' if not own else (
                'checked' if row['id'] in self.checked else 'installed' if row['source'] == 'installed' else 'from ' + str(row['source']))
            provides = row.get('provides') or {}
            self.rows[row['id']] = row
            self.tree.insert('', 'end', iid=row['id'], tags=('bad' if errors else 'good' if row['id'] in self.checked else 'quiet' if not own else '',), values=(
                row['id'], row.get('version') or '', ', '.join(str(v) for key in sorted(provides) for v in (provides[key] if isinstance(provides[key], list) else [])),
                ', '.join(need['id'] for need in row.get('requires') or []), state))
        for index, row in enumerate(shown['errors']):
            self.tree.insert('', 'end', iid='error-%d' % index, tags=('bad',), values=(row.get('path', ''), '', '', '', '; '.join(row.get('errors') or [])))
        self._controls()

    def _controls(self):
        chosen = self.rows.get((self.tree.selection() or [''])[0])
        self.install_button.configure(state='disabled' if self.busy else 'normal')
        self.verify_button.configure(state='disabled' if self.busy else 'normal')
        self.remove_button.configure(state='normal' if chosen and chosen['source'] == 'installed' and not self.busy else 'disabled')

    def _work(self, text, function, done):
        """Run ``function`` in a thread (it starts a fresh interpreter); then ``done(result, error)`` here."""
        self.busy = True
        self.note.set(text)
        self._controls()

        def work():
            try:
                self.results.put((function(), None))
            except Exception as exc:                # noqa: BLE001 - shown in the window
                self.results.put((None, exc))

        def poll():
            if not self.top.winfo_exists():
                return
            try:
                result, error = self.results.get_nowait()
            except queue.Empty:
                self.top.after(100, poll)
                return
            self.busy = False
            done(result, error)
            self._controls()
        threading.Thread(target=work, daemon=True).start()
        self.top.after(50, poll)

    def _changed(self, text):
        self.checked = {}
        self.reload()
        self.note.set(text + '  Restart Flux to use the change.')
        self.status(text + ' Restart Flux to use the change.')

    def _failed(self, title, error):
        self.note.set(str(error))
        messagebox.showerror(title, str(error), parent=self.top)

    def install(self, path=None):
        path = path or filedialog.askopenfilename(parent=self.top, title='Install a pack', filetypes=[('Pack', '*.zip')])
        if not path:
            return
        try:
            packs, _others = pack_store.read_zip(path)
            present = pack_store.installed(self.root, [])
        except (OSError, ValueError) as exc:
            self._failed('Pack not installed', exc)
            return
        names = ['%s %s' % (manifest['id'], manifest['version']) for manifest, _files in packs]
        old = [manifest['id'] for manifest, _files in packs if manifest['id'] in present]
        force = False
        if old and len(packs) == 1:
            if not messagebox.askyesno('Replace the pack', '%s %s is installed. Replace it with %s?' % (old[0], present[old[0]][1]['version'], names[0]), parent=self.top):
                return
            force = True
        if not messagebox.askyesno('Install %s' % ', '.join(names), 'A pack is program code that runs inside Flux with your permissions.\n\n%s\n\nDo you trust its source?'
                                   % Path(path).name, parent=self.top):
            return

        def done(result, error):
            if error:
                self._failed('Pack not installed', error)
            else:
                self._changed('Installed %s.' % ', '.join('%s %s' % (row['id'], row['version']) for row in result['installed']))
        self._work('Installing…', lambda: pack_store.install(path, trust_code=True, force=force, root=self.root), done)

    def remove(self):
        id = (self.tree.selection() or [''])[0]
        if id not in self.rows or not messagebox.askyesno('Remove %s' % id, 'Remove %s from Flux?  Designs that use it cannot be opened until it is installed again.' % id, parent=self.top):
            return

        def done(result, error, force=False):
            if error and not force and 'was changed after it was installed' in str(error):
                if messagebox.askyesno('Changed files', '%s\n\nDelete the changed files too?' % str(error).replace(' Use --force to delete it.', ''), parent=self.top):
                    self._work('Removing…', lambda: pack_store.remove(id, force=True, root=self.root), lambda r, e: done(r, e, True))
                return
            if error:
                self._failed('Pack not removed', error)
            else:
                self._changed('Removed %s.' % id)
        self._work('Removing…', lambda: pack_store.remove(id, root=self.root), done)

    def verify(self):
        def done(result, error):
            if error:
                self._failed('Check failed', error)
                return
            self.checked = {row['id']: row['errors'] for row in result['packs']}
            self.reload()
            bad = sum(1 for row in result['packs'] if not row['ok'])
            self.note.set('%d packs checked, %s.' % (len(result['packs']), '%d with problems' % bad if bad else 'all in order'))
        self._work('Checking…', lambda: pack_store.verify(root=self.root), done)
