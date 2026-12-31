"""Flux widgets and styles on top of the shared RF-FIELDWORK theme (uikit.fieldwork_tk, unchanged).

One look for every window: ``apply_theme`` on the root, ``window`` for each dialog.  Everything inside a window sits on
one panel colour, so labels and frames need no style names; the few areas on the window colour use the ``Bg.`` styles.
"""
import base64
import struct
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
import zlib

from _vendor.vco_shared.uikit import fieldwork_tk as fw

PRODUCT = 'flux'
ACCENT = fw.accent(PRODUCT)
TINT = fw._mix(fw.PANEL, ACCENT, .20)          # selected segment / row on the panel colour
HOVER = '#2A302C'
INPUT = fw.PLOT_BG                             # entries read as wells in the panel


# --- fonts -----------------------------------------------------------------------------------------------------------
def _named_font(root, name):
    """tkfont.nametofont(name, root=root), which needs Python 3.10."""
    return tkfont.Font(root=root, name=name, exists=True)


def _families(root):
    """(sans, mono) of the theme's preferred families; X core fonts are listed in lower case, fontconfig ones are not."""
    have = {name.casefold(): name for name in tkfont.families(root)}
    pick = lambda names: next((have[name.casefold()] for name in names if name.casefold() in have), None)
    sans = pick(fw._FAMILIES) or _named_font(root, 'TkDefaultFont').actual('family')
    return sans, pick(fw._MONO) or sans


def fonts(widget):
    return getattr(widget._root(), 'fw_fonts', None) or {key: 'TkDefaultFont' for key in ('title', 'h2', 'body', 'small', 'mono', 'num')}


# --- small images (check and radio marks) ------------------------------------------------------------------------------
def _png(width, height, pixel):
    rows = b''.join(b'\x00' + b''.join(struct.pack('4B', *pixel(x, y)) for x in range(width)) for y in range(height))
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return base64.b64encode(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)) +
                            chunk(b'IDAT', zlib.compress(rows, 9)) + chunk(b'IEND', b''))


def _rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _segment_distance(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0., min(1., ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** .5


def _mark(kind, edge, fill, mark, size=14, pad=6):
    """A 14 px check box / radio button with ``pad`` transparent pixels on its right (the gap to the text)."""
    edge, fill, mark = _rgb(edge), _rgb(fill), _rgb(mark) if mark else None
    ramp = lambda distance: max(0., min(1., .5 - distance))
    mix = lambda a, b, t: tuple(a[i] + (b[i] - a[i]) * t for i in range(3))

    def pixel(x, y):
        if x >= size:
            return 0, 0, 0, 0
        px, py, half = x + .5, y + .5, size / 2
        if kind == 'radio':
            outer = ((px - half) ** 2 + (py - half) ** 2) ** .5 - (half - .5)
        else:                                          # rounded square, radius 2.5
            qx, qy = abs(px - half) - (half - 3), abs(py - half) - (half - 3)
            outer = (max(qx, 0) ** 2 + max(qy, 0) ** 2) ** .5 + min(max(qx, qy), 0) - 2.5
        color = mix(edge, fill, ramp(outer + 1.2))
        if mark:
            if kind == 'radio':
                inside = ((px - half) ** 2 + (py - half) ** 2) ** .5 - 3.2
            else:
                inside = min(_segment_distance(px, py, 3.4, 7.2, 6., 9.8), _segment_distance(px, py, 6., 9.8, 10.8, 4.4)) - .85
            color = mix(color, mark, ramp(inside))
        return tuple(int(round(c)) for c in color) + (int(round(255 * ramp(outer))),)
    return _png(size + pad, size, pixel)


def _indicators(root, style):
    """Check and radio marks as images: a real tick instead of the clam theme's cross."""
    if getattr(root, '_flux_marks', None):
        return
    images = {}
    for kind in ('check', 'radio'):
        for state, colors in dict(off=(fw.MUTED, INPUT, None), on=(ACCENT, ACCENT if kind == 'check' else INPUT, fw.INK if kind == 'check' else ACCENT),
                                  off_disabled=(fw.LINE, fw.PANEL, None), on_disabled=(fw.MUTED, fw.MUTED if kind == 'check' else fw.PANEL, fw.PANEL if kind == 'check' else fw.MUTED),
                                  hover=(ACCENT, INPUT, None)).items():
            images[kind, state] = tk.PhotoImage(master=root, data=_mark(kind, *colors))
    root._flux_marks = images
    for kind, name in (('check', 'Checkbutton'), ('radio', 'Radiobutton')):
        element = 'Flux%s.indicator' % name
        try:
            style.element_create(element, 'image', images[kind, 'off'], ('disabled', 'selected', images[kind, 'on_disabled']),
                                 ('disabled', images[kind, 'off_disabled']), ('selected', images[kind, 'on']),
                                 ('active', images[kind, 'hover']), sticky='w')
        except tk.TclError:                            # a second root in one interpreter
            pass
        style.layout('T' + name, [(name + '.padding', {'sticky': 'nswe', 'children': [
            (element, {'side': 'left', 'sticky': ''}),
            (name + '.focus', {'side': 'left', 'sticky': 'w', 'children': [(name + '.label', {'sticky': 'nswe'})]})]})])


# --- theme -------------------------------------------------------------------------------------------------------------
def apply_theme(root):
    """Theme of the main window: the shared kit, then the Flux styles."""
    style = fw.apply(root, product=PRODUCT)
    sans, mono = _families(root)
    for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont', 'TkCaptionFont', 'TkSmallCaptionFont', 'TkIconFont', 'TkTooltipFont'):
        _named_font(root, name).configure(family=sans)
    _named_font(root, 'TkFixedFont').configure(family=mono)
    root.fw_fonts = {key: ((mono if key == 'mono' else sans,) + value[1:]) for key, value in root.fw_fonts.items()}
    body, small, bold = (sans, 10), (sans, 9), (sans, 10, 'bold')
    panel, bg, raised = fw.PANEL, fw.BG, fw.RAISED

    style.configure('.', background=panel, font=body, focuscolor=panel)
    style.configure('TFrame', background=panel)
    style.configure('Bg.TFrame', background=bg)
    style.configure('Raised.TFrame', background=raised)
    style.configure('Line.TFrame', background=fw.LINE)
    for name, options in {
            'TLabel': dict(background=panel), 'Bg.TLabel': dict(background=bg), 'BgMuted.TLabel': dict(background=bg, foreground=fw.DIM, font=small),
            'Raised.TLabel': dict(background=raised), 'Muted.TLabel': dict(foreground=fw.DIM, font=small),
            'Note.TLabel': dict(foreground=fw.DIM, font=small), 'Unit.TLabel': dict(foreground=fw.MUTED, font=small),
            'Section.TLabel': dict(background=panel, foreground=fw.TEXT, font=bold),
            'Eyebrow.TLabel': dict(foreground=fw.DIM, font=(sans, 9, 'bold')), 'H2.TLabel': dict(font=(sans, 12, 'bold')),
            'Ok.TLabel': dict(foreground=fw.OK, font=small), 'Warn.TLabel': dict(foreground=fw.WARN, font=small),
            'Error.TLabel': dict(foreground=fw.ERR, font=small), 'Help.TLabel': dict(foreground=fw.MUTED, font=(sans, 9, 'bold')),
            'Mono.TLabel': dict(font=(mono, 9), foreground=fw.DIM)}.items():
        style.configure(name, **options)

    # buttons: quiet by default, one accent per view
    style.configure('TButton', font=body, padding=(12, 5), anchor='center')
    style.map('TButton', background=[('disabled', panel), ('pressed', fw.LINE), ('active', HOVER)],
              foreground=[('disabled', fw.MUTED)], bordercolor=[('disabled', fw.LINE), ('focus', ACCENT)])
    style.configure('Primary.TButton', font=bold, padding=(18, 6))
    style.configure('Bar.TButton', width=0, background=panel, foreground=fw.DIM, bordercolor=panel, lightcolor=panel, darkcolor=panel, padding=(8, 4))
    style.map('Bar.TButton', background=[('disabled', panel), ('active', raised)], foreground=[('disabled', fw.MUTED), ('active', fw.TEXT)],
              bordercolor=[('focus', fw.LINE), ('active', raised)], lightcolor=[('active', raised)], darkcolor=[('active', raised)])
    style.configure('Small.TButton', width=0, padding=(8, 3), font=small)
    style.configure('Danger.TButton', foreground=fw.ERR)
    style.configure('Link.TButton', width=0, background=panel, foreground=ACCENT, bordercolor=panel, lightcolor=panel, darkcolor=panel, padding=(0, 1), font=small, anchor='w')
    style.map('Link.TButton', background=[('active', panel), ('disabled', panel)], foreground=[('disabled', fw.MUTED), ('active', fw.TEXT)], bordercolor=[('focus', fw.LINE)])
    style.configure('ModeActive.TButton', background=TINT, foreground=ACCENT, bordercolor=ACCENT)
    style.map('ModeActive.TButton', background=[('active', TINT)], foreground=[('active', fw.TEXT)])
    # a bar button whose panel is open
    style.configure('Open.TButton', width=0, background=TINT, foreground=ACCENT, bordercolor=ACCENT, lightcolor=TINT, darkcolor=TINT, padding=(8, 4))
    style.map('Open.TButton', background=[('active', TINT)], foreground=[('active', fw.TEXT)], bordercolor=[('active', ACCENT)],
              lightcolor=[('active', TINT)], darkcolor=[('active', TINT)])
    style.configure('TMenubutton', width=0, background=raised, foreground=fw.TEXT, bordercolor=fw.LINE, lightcolor=raised, darkcolor=raised,
                    arrowcolor=fw.DIM, padding=(10, 5), font=body)
    style.map('TMenubutton', background=[('disabled', panel), ('active', HOVER)], foreground=[('disabled', fw.MUTED)])
    style.configure('Bar.TMenubutton', width=0, background=panel, foreground=fw.DIM, bordercolor=panel, lightcolor=panel, darkcolor=panel, padding=(8, 4))
    style.map('Bar.TMenubutton', background=[('active', raised)], foreground=[('disabled', fw.MUTED), ('active', fw.TEXT)])
    style.configure('Segment.Toolbutton', background=raised, foreground=fw.DIM, bordercolor=fw.LINE, lightcolor=raised, darkcolor=raised,
                    padding=(14, 5), font=bold, relief='flat', anchor='center')
    style.map('Segment.Toolbutton', background=[('selected', ACCENT), ('active', HOVER)],
              foreground=[('selected', fw.INK), ('disabled', fw.MUTED), ('active', fw.TEXT)], relief=[('selected', 'flat')],
              lightcolor=[('selected', ACCENT)], darkcolor=[('selected', ACCENT)], bordercolor=[('selected', ACCENT), ('focus', ACCENT)])

    # inputs
    for name in ('TEntry', 'TCombobox', 'TSpinbox'):
        style.configure(name, fieldbackground=INPUT, background=panel, lightcolor=INPUT, darkcolor=INPUT, bordercolor=fw.LINE, padding=(7, 4))
        style.map(name, fieldbackground=[('disabled', panel), ('readonly', INPUT)], foreground=[('disabled', fw.MUTED)],
                  lightcolor=[('focus', INPUT), ('disabled', panel)], darkcolor=[('disabled', panel)],
                  bordercolor=[('focus', ACCENT), ('active', fw.MUTED)], background=[('active', panel)],
                  selectbackground=[('!focus', INPUT)], selectforeground=[('!focus', fw.TEXT)])
        style.configure('Invalid.' + name, bordercolor=fw.ERR)
        style.map('Invalid.' + name, bordercolor=[('focus', fw.ERR), ('active', fw.ERR)])
    style.map('TEntry', selectbackground=[], selectforeground=[])
    root.option_add('*TCombobox*Listbox.background', fw.RAISED)
    root.option_add('*TCombobox*Listbox.selectBackground', TINT)
    root.option_add('*TCombobox*Listbox.selectForeground', ACCENT)
    root.option_add('*TCombobox*Listbox.font', body)
    root.option_add('*Menu.font', body)
    root.option_add('*Menu.foreground', fw.TEXT)
    root.option_add('*Menu.activeForeground', ACCENT)
    root.option_add('*Menu.disabledForeground', fw.MUTED)
    root.option_add('*Menu.relief', 'flat')

    _indicators(root, style)
    for name in ('TCheckbutton', 'TRadiobutton'):
        style.configure(name, background=panel, padding=(0, 3), font=body)
        style.map(name, background=[('active', panel)], foreground=[('disabled', fw.MUTED), ('active', fw.TEXT)])

    # tabs: text on the panel, the selected one underlined by the accent
    style.configure('TNotebook', background=panel, bordercolor=fw.LINE, lightcolor=panel, darkcolor=panel, borderwidth=0, tabmargins=(0, 0, 0, 0))
    style.configure('TNotebook.Tab', background=panel, foreground=fw.DIM, bordercolor=panel, lightcolor=panel, darkcolor=panel, padding=(14, 7), font=bold)
    style.map('TNotebook.Tab', background=[('selected', raised), ('active', panel)], foreground=[('selected', ACCENT), ('active', fw.TEXT)],
              lightcolor=[('selected', raised)], bordercolor=[('selected', raised)], padding=[('selected', (14, 7))], expand=[('selected', (0, 0, 0, 0))])
    style.configure('Main.TNotebook', background=bg, tabmargins=(16, 8, 0, 0))
    style.configure('Main.TNotebook.Tab', background=bg, bordercolor=bg, lightcolor=bg, darkcolor=bg, padding=(18, 8), font=(sans, 11, 'bold'))
    style.map('Main.TNotebook.Tab', background=[('selected', panel), ('active', bg)], foreground=[('selected', ACCENT), ('active', fw.TEXT)],
              lightcolor=[('selected', panel)], bordercolor=[('selected', panel)], padding=[('selected', (18, 8))], expand=[('selected', (0, 0, 0, 0))])

    style.configure('TLabelframe', background=panel, bordercolor=fw.LINE)
    style.configure('TLabelframe.Label', background=panel, foreground=fw.DIM, font=small)
    style.configure('Treeview', background=INPUT, fieldbackground=INPUT, bordercolor=fw.LINE, lightcolor=INPUT, darkcolor=INPUT, borderwidth=0,
                    font=body, rowheight=max(24, tkfont.Font(root=root, font=body).metrics('linespace') + 8))
    style.map('Treeview', background=[('selected', TINT)], foreground=[('selected', fw.TEXT)])
    style.configure('Treeview.Heading', background=panel, foreground=fw.DIM, font=small, padding=(6, 5), relief='flat', bordercolor=panel)
    style.map('Treeview.Heading', background=[('active', raised)], foreground=[('active', fw.TEXT)])

    # slim scrollbars without arrow buttons
    for orient, sticky in (('Vertical', 'ns'), ('Horizontal', 'we')):
        name = orient + '.TScrollbar'
        style.layout(name, [(orient + '.Scrollbar.trough', {'sticky': sticky, 'children': [
            (orient + '.Scrollbar.thumb', {'expand': '1', 'sticky': 'nswe'})]})])
        style.configure(name, background=fw.LINE, troughcolor=panel, bordercolor=panel, lightcolor=fw.LINE, darkcolor=fw.LINE,
                        gripcount=0, arrowsize=10, borderwidth=0)
        style.map(name, background=[('disabled', panel), ('active', fw.MUTED)], lightcolor=[('disabled', panel), ('active', fw.MUTED)],
                  darkcolor=[('disabled', panel), ('active', fw.MUTED)])
    style.configure('Horizontal.TProgressbar', background=ACCENT, troughcolor=raised, bordercolor=panel, lightcolor=ACCENT, darkcolor=ACCENT, thickness=4, borderwidth=0)
    style.configure('TSeparator', background=fw.LINE)
    style.configure('TPanedwindow', background=panel)
    style.configure('Sash', sashthickness=8, background=panel)
    guard_combobox_wheel(root)
    return style


def window(parent, title, subtitle='', geometry=None, resizable=True, key=None):
    """A themed dialog window: title bar text, the product header, Escape closes.  Returns (toplevel, body frame)."""
    top = tk.Toplevel(parent)
    top.withdraw()
    root = parent._root()
    for name in ('_fw_accent', 'fw_fonts'):
        if hasattr(root, name):
            setattr(top, name, getattr(root, name))
    top.configure(bg=fw.PANEL, highlightthickness=1, highlightbackground=fw.LINE, highlightcolor=fw.MUTED)
    top.title('Flux Studio — ' + title)
    owner = parent.winfo_toplevel()
    if owner.winfo_viewable():
        top.transient(owner)
    header = tk.Frame(top, bg=fw.PANEL)
    header.pack(fill='x', padx=20, pady=(16, 4))
    tk.Label(header, text=title, bg=fw.PANEL, fg=fw.TEXT, font=fonts(top)['title']).pack(side='left')
    if subtitle:
        tk.Label(header, text=subtitle, bg=fw.PANEL, fg=fw.DIM, font=fonts(top)['small']).pack(side='left', padx=(12, 0), pady=(4, 0))
    body = ttk.Frame(top, padding=(20, 8, 20, 16))
    body.pack(fill='both', expand=True)
    top.bind('<Escape>', lambda _e: top.event_generate('<<CloseWindow>>') if top.protocol('WM_DELETE_WINDOW') else top.destroy())
    top.bind('<<CloseWindow>>', lambda _e: top.tk.call(top.protocol('WM_DELETE_WINDOW')))
    if not resizable:
        top.resizable(False, False)
    if geometry:
        top.geometry(geometry)
    return top, body


def show(top, parent, size=None):
    """Centre ``top`` on the window of ``parent`` (inside the screen) and show it."""
    owner = parent.winfo_toplevel()
    top.update_idletasks()
    width, height = size or (top.winfo_reqwidth(), top.winfo_reqheight())
    width, height = min(width, top.winfo_screenwidth() - 40), min(height, top.winfo_screenheight() - 80)
    x = owner.winfo_rootx() + (owner.winfo_width() - width) // 2
    y = owner.winfo_rooty() + (owner.winfo_height() - height) // 3
    x = max(0, min(x, top.winfo_screenwidth() - width))
    y = max(0, min(y, top.winfo_screenheight() - height - 40))
    top.geometry('%dx%d+%d+%d' % (width, height, x, y))
    if not size:
        _grow_with_content(top)
    top.deiconify()
    top.lift()


def _grow_with_content(top):
    """Make the shown window taller when its content needs it later (a longer note, more rows): the buttons at the
    bottom stay in sight.  A size the user drags is kept until the content changes."""
    state = dict(needs=top.winfo_reqheight(), job=None)

    def check():
        state['job'] = None
        needs = top.winfo_reqheight()
        if needs == state['needs']:
            return
        state['needs'] = needs
        height = min(needs, top.winfo_screenheight() - 80)
        if height > top.winfo_height():
            top.geometry('%dx%d' % (top.winfo_width(), height))              # the place stays: title bars would shift it
            if top.winfo_rooty() + height > top.winfo_screenheight() - 40:
                top.geometry('+%d+%d' % (top.winfo_x(), max(0, top.winfo_screenheight() - height - 40)))

    def changed(_event):                             # also sent for every widget inside
        if state['job'] is None:
            state['job'] = top.after_idle(check)
    top.bind('<Configure>', changed, add='+')


# --- widgets -------------------------------------------------------------------------------------------------------------
class Tooltip:
    """Hover help; ``text`` is a string or a callable (empty = nothing shown)."""

    def __init__(self, widget, text, delay=350):
        self.widget, self.text, self.delay, self.tip, self.after = widget, text, delay, None, None
        widget.bind('<Enter>', self._enter, add='+')
        widget.bind('<Leave>', self.hide, add='+')
        widget.bind('<ButtonPress>', self.hide, add='+')
        widget.bind('<Destroy>', self.hide, add='+')

    def _enter(self, _event=None):
        self.hide()
        self.after = self.widget.after(self.delay, self.show)

    def show(self):
        self.after = None
        text = self.text() if callable(self.text) else self.text
        if not text or not self.widget.winfo_exists():
            return
        self.tip = tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tk.Label(tip, text=text, justify='left', wraplength=360, bg=fw.RAISED, fg=fw.TEXT, font=fonts(self.widget)['small'],
                 highlightthickness=1, highlightbackground=fw.LINE, padx=10, pady=7).pack()
        tip.update_idletasks()
        x, y = self.widget.winfo_rootx(), self.widget.winfo_rooty() + self.widget.winfo_height() + 5
        x = max(4, min(x, tip.winfo_screenwidth() - tip.winfo_reqwidth() - 4))
        if y + tip.winfo_reqheight() > tip.winfo_screenheight():
            y = self.widget.winfo_rooty() - tip.winfo_reqheight() - 5
        tip.wm_geometry('+%d+%d' % (x, y))

    def hide(self, _event=None):
        if self.after is not None:
            try:
                self.widget.after_cancel(self.after)
            except tk.TclError:
                pass
            self.after = None
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None


class Segmented(ttk.Frame):
    """A row of exclusive choices bound to ``variable``: options = [(value, label[, help])]."""

    def __init__(self, parent, variable, options, command=None, width=None):
        super().__init__(parent)
        self.buttons = {}
        for index, option in enumerate(options):
            value, label = option[:2]
            button = ttk.Radiobutton(self, text=label, value=value, variable=variable, style='Segment.Toolbutton', command=command)
            if width:
                button.configure(width=width)
            button.grid(row=0, column=index, sticky='nsew', padx=(0 if index == 0 else 1, 0))
            self.columnconfigure(index, weight=1)
            if len(option) > 2:
                Tooltip(button, option[2])
            self.buttons[value] = button


class Collapsible(ttk.Frame):
    """A titled group that folds; ``summary`` (a StringVar) stays readable beside the title."""

    def __init__(self, parent, title, opened=True, summary=None, on_toggle=None):
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.opened = tk.BooleanVar(master=self, value=opened)
        self.on_toggle = on_toggle
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky='ew')
        self.head = head
        self.arrow = tk.Canvas(head, width=12, height=12, bg=fw.PANEL, highlightthickness=0, cursor='hand2')
        self.arrow.pack(side='left', padx=(0, 6))
        self.title = ttk.Label(head, text=title, style='Section.TLabel', cursor='hand2')
        self.title.pack(side='left')
        widgets = [head, self.arrow, self.title]
        if summary is not None:
            label = ttk.Label(head, textvariable=summary, style='Muted.TLabel', cursor='hand2')
            label.pack(side='left', padx=(10, 0))
            widgets.append(label)
        for widget in widgets:
            widget.bind('<Button-1>', lambda _e: self.toggle())
        self.body = ttk.Frame(self, padding=(0, 6, 0, 4))
        self.body.columnconfigure(0, weight=1)
        self.set(opened)

    def toggle(self):
        self.set(not self.opened.get())

    def set(self, opened):
        self.opened.set(bool(opened))
        self.arrow.delete('all')
        points = (2, 4, 10, 4, 6, 9) if opened else (4, 2, 9, 6, 4, 10)
        self.arrow.create_polygon(*points, fill=fw.DIM, outline='')
        if opened:
            self.body.grid(row=1, column=0, sticky='nsew')
        else:
            self.body.grid_remove()
        if self.on_toggle:
            self.on_toggle(self.opened.get())


def pretty(value):
    """Readable text of a stored option: 'same_side_paired' -> 'Same side paired'."""
    if isinstance(value, bool):
        return 'on' if value else 'off'
    if isinstance(value, float):
        return '%.10g' % value
    text = str(value).replace('_', ' ').strip()
    return text[:1].upper() + text[1:] if text.islower() else text


class ChoiceBox(ttk.Combobox):
    """Read-only list that shows readable texts while ``variable`` keeps the stored value.

    ``values`` (configure / cget) are the stored values; ``show`` maps one to its text."""

    def __init__(self, parent, variable, values=(), show=pretty, state='readonly', **options):
        options.pop('textvariable', None)              # the shown text is separate from the stored value
        self._variable, self._show, self._values = variable, show, tuple(values)
        self._text = tk.StringVar(master=parent)
        super().__init__(parent, textvariable=self._text, state=state, values=[show(v) for v in self._values], **options)
        self._trace = variable.trace_add('write', lambda *_: self._from_variable())
        super().bind('<<ComboboxSelected>>', self._picked)
        self.bind('<Destroy>', self._drop, add='+')
        self._from_variable()

    def _drop(self, event):
        if event.widget is self and self._trace:
            try:
                self._variable.trace_remove('write', self._trace)
            except tk.TclError:
                pass
            self._trace = None

    def _from_variable(self):
        value = str(self._variable.get())
        self._text.set(self._show(value) if value else '')

    def set(self, value):
        """Choose a stored value."""
        self._variable.set(value)

    def _picked(self, _event=None):
        index = self.current()
        if 0 <= index < len(self._values):
            self._variable.set(self._values[index])
        self.selection_clear()

    def bind(self, sequence=None, func=None, add=None):
        # the own <<ComboboxSelected>> handler (text -> stored value) always runs first
        return super().bind(sequence, func, '+' if sequence == '<<ComboboxSelected>>' else add)

    def configure(self, cnf=None, **options):
        options = dict(cnf or {}, **options)
        if 'values' in options:
            self._values = tuple(str(v) for v in options['values'])
            options['values'] = [self._show(v) for v in self._values]
        if not options:
            return super().configure()
        return super().configure(**options)
    config = configure

    def cget(self, key):
        return self._values if key == 'values' else super().cget(key)

    def __getitem__(self, key):
        return self.cget(key)

    def __setitem__(self, key, value):
        self.configure({key: value})


class Placeholder:
    """Quiet text inside an empty entry that says what a blank value means; ``text`` is a string or a callable."""

    def __init__(self, entry, variable, text):
        self.entry, self.variable, self.text = entry, variable, text
        self.label = tk.Label(entry, bg=INPUT, fg=fw.MUTED, font=fonts(entry)['small'], cursor='xterm', bd=0, padx=0, pady=0)
        self.label.bind('<Button-1>', lambda _e: entry.focus_set())
        entry.bind('<FocusIn>', lambda _e: self.refresh(True), add='+')
        entry.bind('<FocusOut>', lambda _e: self.refresh(False), add='+')
        self.trace = variable.trace_add('write', lambda *_: self.refresh())
        entry.bind('<Destroy>', self._drop, add='+')
        self.refresh(False)

    def _drop(self, _event):
        if self.trace:
            self.variable.trace_remove('write', self.trace)
            self.trace = None

    def refresh(self, focused=None):
        if not self.trace:
            return
        focused = self.entry.focus_displayof() is self.entry if focused is None else focused
        text = self.text() if callable(self.text) else self.text
        if str(self.variable.get()).strip() or focused or not text:
            self.label.place_forget()
        else:
            self.label.configure(text=text)
            right = str(self.entry.cget('justify')) == 'right'
            self.label.place(relx=1. if right else 0., x=-8 if right else 8, rely=.5, anchor='e' if right else 'w')


class ScaledVar:
    """A StringVar in GHz bound to a stored one in Hz (both directions; lists of numbers too).  Text that is no number is
    passed through unchanged, so the validation message shows what was typed."""

    def __init__(self, master, stored, factor=1e9):
        self.stored, self.factor, self._busy = stored, factor, False
        self.variable = tk.StringVar(master=master)
        self._pull()
        self._traces = [(stored, stored.trace_add('write', lambda *_: self._pull())),
                        (self.variable, self.variable.trace_add('write', lambda *_: self._push()))]

    def _convert(self, text, factor):
        out = []
        for token in str(text).replace(',', ' ').split():
            try:
                out.append('%.12g' % (float(token) * factor))
            except ValueError:
                return str(text)
        return ' '.join(out)

    def _pull(self):
        if not self._busy:
            self._busy = True
            self.variable.set(self._convert(self.stored.get(), 1 / self.factor))
            self._busy = False

    def _push(self):
        if not self._busy:
            self._busy = True
            self.stored.set(self._convert(self.variable.get(), self.factor))
            self._busy = False


def help_mark(parent, text):
    """A quiet '?' with hover help."""
    label = ttk.Label(parent, text='?', style='Help.TLabel', cursor='question_arrow', padding=(4, 0))
    Tooltip(label, text, delay=120)
    return label


def form_row(parent, row, label, widget_factory, unit='', help='', width=None):
    """One settings line: label (hover help) | input | unit.  Returns (label, input)."""
    name = ttk.Label(parent, text=label)
    name.grid(row=row, column=0, sticky='w', padx=(0, 12), pady=3)
    widget = widget_factory(parent)
    widget.grid(row=row, column=1, sticky='ew', pady=3)
    if unit:
        ttk.Label(parent, text=unit, style='Unit.TLabel').grid(row=row, column=2, sticky='w', padx=(6, 0))
    if help:
        Tooltip(name, help)
        help_mark(parent, help).grid(row=row, column=3, sticky='e')
    return name, widget


def text_box(parent, **options):
    """tk.Text in the theme (monospaced)."""
    options.setdefault('font', fonts(parent)['mono'])
    return tk.Text(parent, bg=INPUT, fg=fw.TEXT, insertbackground=ACCENT, selectbackground=fw._mix(fw.BG, ACCENT, .35),
                   relief='flat', bd=0, highlightthickness=1, highlightbackground=fw.LINE, highlightcolor=ACCENT, padx=8, pady=6, **options)


def guard_combobox_wheel(root):
    """The mouse wheel changes a combobox only while it has the keyboard focus; otherwise it scrolls the panel under the
    pointer, so scrolling a form never edits it."""
    def scroll_parent(widget, step):
        parent = widget.master
        while parent is not None:
            if parent.winfo_class() == 'Canvas' and str(parent.cget('yscrollcommand')):
                parent.yview_scroll(3 * step, 'units')
                return
            parent = parent.master

    def wheel(event, step=None):
        widget = event.widget
        if step is None:
            step = -1 if event.delta > 0 else 1
        try:
            focused = widget.focus_get() is widget
        except (KeyError, AttributeError):             # focus in a closed popdown
            focused = False
        if focused:
            widget.tk.call('ttk::combobox::Scroll', widget, step)
        elif not isinstance(widget, str):
            scroll_parent(widget, step)
        return 'break'

    root.bind_class('TCombobox', '<MouseWheel>', wheel)
    root.bind_class('TCombobox', '<Button-4>', lambda e: wheel(e, -1))
    root.bind_class('TCombobox', '<Button-5>', lambda e: wheel(e, 1))


def bind_status(variable, chip, busy=lambda: False):
    """Show a status text in a fw.StatusChip; its state follows the wording (and ``busy``)."""
    def refresh(*_unused):
        message = variable.get()
        lower = message.lower()
        if any(word in lower for word in ('failed', 'could not', 'exception', 'rejected:', 'invalid', 'error')) and ' 0 failed' not in lower:
            state = 'error'
        elif busy():
            state = 'running'
        elif any(word in lower for word in ('warning', 'unavailable', 'missing', 'cancel', 'adjust', 'incomplete')) and ' 0 cancel' not in lower:
            state = 'warn'
        elif any(word in lower for word in ('saved', 'finished', 'complete', 'validated', 'loaded', 'generated', 'ready to generate')):
            state = 'done'
        else:
            state = 'idle'
        first, _, rest = message.partition('\n')
        first = '' if first.strip('. ').lower() == str(chip.LABELS.get(state, '')).lower() else first     # not 'Ready  Ready'
        chip.set(state, first if len(first) <= 150 else first[:147] + '…')
    variable.trace_add('write', refresh)
    refresh()
    return refresh
