"""Chart pages of the EM page.

A page is one notebook tab that holds charts as tiles, at most three in a row (four as two by two), and beside them
the curve legend of the chart in use, where single curves are shown or hidden.
"""
import math
import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont

from _vendor.vco_shared.uikit import fieldwork_tk as fw
import ui_kit

MIN_TILE_HEIGHT = 170               # a page scrolls when its rows no longer fit at this height
SHOWN, HIDDEN = '\u25a0 ', '\u25a1 '


def grid_columns(count):
    return 2 if count == 4 else max(1, min(count, 3))


class ChartPage(ttk.Frame):
    """``charts`` are the EM page's chart records; this class places their tiles and legend lists."""

    def __init__(self, parent):
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.charts, self.active, self._shape = [], None, (0, 0)
        self.canvas = tk.Canvas(self, bg=fw.PANEL, highlightthickness=0, width=380, height=290, yscrollincrement=20)   # the pane split
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.scrollbar = ttk.Scrollbar(self, command=self.canvas.yview)
        self.scrollbar.grid(row=0, column=1, sticky='ns')
        self.scrollbar.grid_remove()
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.body = ttk.Frame(self.canvas)
        self._window = self.canvas.create_window(0, 0, window=self.body, anchor='nw')
        self.canvas.bind('<Configure>', lambda _event: self.arrange())
        self.legend = ttk.Frame(self, padding=(8, 2, 2, 0))
        self.legend.grid(row=0, column=2, sticky='nsew')
        self.legend.columnconfigure(0, weight=1)
        self.legend.rowconfigure(1, weight=1)
        head = ttk.Frame(self.legend)
        head.grid(row=0, column=0, sticky='ew')
        ttk.Label(head, text='Curves', style='Section.TLabel').pack(side='left', padx=(0, 8))
        self.none_button = ttk.Button(head, text='None', style='Small.TButton', command=lambda: self._all(False))
        self.none_button.pack(side='right')
        self.all_button = ttk.Button(head, text='All', style='Small.TButton', command=lambda: self._all(True))
        self.all_button.pack(side='right', padx=(0, 4))
        ui_kit.Tooltip(self.all_button, 'Show every curve of the chart in use.')
        ui_kit.Tooltip(self.none_button, 'Hide every curve of the chart in use.')
        self.legend_body = ttk.Frame(self.legend)
        self.legend_body.grid(row=1, column=0, sticky='nsew', pady=(4, 0))
        self.legend_body.columnconfigure(0, weight=1)
        self.legend_body.rowconfigure(0, weight=1)
        self.legend.grid_remove()

    # -- legend ----------------------------------------------------------------------------------------------------
    def make_listing(self, on_toggle, on_select):
        """A chart's curve list: a click on the box shows or hides the curve, a click on the name marks its result."""
        frame = ttk.Frame(self.legend_body)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        font = ui_kit.fonts(self)['small']
        listing = tk.Listbox(frame, width=22, height=3, bg=fw.PANEL, fg=fw.TEXT, selectbackground=ui_kit.TINT,
                             selectforeground=fw.TEXT, font=font, relief='flat', bd=0, highlightthickness=0,
                             exportselection=False, activestyle='none')
        listing.grid(row=0, column=0, sticky='nsew')
        for orient, command, place in (('vertical', listing.yview, dict(row=0, column=1, sticky='ns')),
                                       ('horizontal', listing.xview, dict(row=1, column=0, sticky='ew'))):
            bar = ttk.Scrollbar(frame, orient=orient, command=command)
            bar.grid(**place)
            bar.grid_remove()

            def shown(first, last, bar=bar):
                bar.set(first, last)
                bar.grid_remove() if float(first) <= 0 and float(last) >= 1 else bar.grid()
            listing.configure(**{('yscrollcommand' if orient == 'vertical' else 'xscrollcommand'): shown})
        box_width = tkfont.Font(root=self, font=font).measure(SHOWN) + 4

        def click(event):
            index = listing.nearest(event.y)
            area = listing.bbox(index) if index >= 0 else None
            if area and area[1] <= event.y <= area[1] + area[3] and event.x <= box_width - min(0, area[0] - 2):
                on_toggle(index)
                return 'break'
        listing.bind('<Button-1>', click)
        listing.bind('<space>', lambda _event: [on_toggle(i) for i in listing.curselection()])
        listing.bind('<<ListboxSelect>>', lambda _event: [on_select(i) for i in listing.curselection()[:1]])
        ui_kit.Tooltip(listing, 'Click a box to show or hide its curve; click the name to mark that result.')
        return frame, listing

    def _all(self, shown):
        if self.active:
            self.active['show_all'](shown)

    def refresh_legend(self):
        """The list of the chart in use; the area is there while a chart on this page has curves to choose from."""
        useful = any(chart['legend_useful'] and chart['visible'].get() for chart in self.charts)
        for chart in self.charts:
            if chart is self.active and chart['visible'].get():
                chart['legend'].grid(row=0, column=0, sticky='nsew')
            else:
                chart['legend'].grid_remove()
        if not useful:
            self.legend.grid_remove()
            return
        longest = max([len(label) for chart in self.charts for label in chart['legend_labels']] or [0])
        widest = max(16, int((self.winfo_width() or 800) * .30) // 8)
        for chart in self.charts:
            chart['listing'].configure(width=max(16, min(longest + 3, widest, 34)))
        self.legend.grid()

    # -- tiles -----------------------------------------------------------------------------------------------------
    def add(self, chart):
        self.charts.append(chart)
        self.arrange()
        self.select(chart)

    def remove(self, chart):
        index = self.charts.index(chart)
        self.charts.remove(chart)
        chart['frame'].destroy()
        chart['legend'].destroy()
        if self.active is chart:
            self.active = self.charts[min(index, len(self.charts) - 1)] if self.charts else None
        if self.charts:
            self.arrange()
            self.select(self.active)

    def select(self, chart):
        self.active = chart
        for other in self.charts:
            color = ui_kit.ACCENT if other is chart and len(self.charts) > 1 else fw.LINE
            other['frame'].configure(highlightbackground=color, highlightcolor=color)
        self.refresh_legend()

    def arrange(self):
        count = len(self.charts)
        columns = grid_columns(count)
        rows = max(1, int(math.ceil(count / float(columns))))
        old_columns, old_rows = self._shape
        for index in range(max(columns, old_columns)):
            self.body.columnconfigure(index, weight=1 if index < columns else 0, uniform='tile' if index < columns else '')
        for index in range(max(rows, old_rows)):
            self.body.rowconfigure(index, weight=1 if index < rows else 0, uniform='tile' if index < rows else '')
        self._shape = (columns, rows)
        for index, chart in enumerate(self.charts):
            chart['frame'].grid(row=index // columns, column=index % columns, sticky='nsew',
                                padx=(0 if index % columns == 0 else 4, 0), pady=(0 if index < columns else 4, 0))
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        full = max(height, rows * MIN_TILE_HEIGHT) if count > 1 else height
        self.canvas.itemconfigure(self._window, width=width, height=full)
        self.canvas.configure(scrollregion=(0, 0, width, full))
        if full > height > 1:
            self.scrollbar.grid()
        else:
            self.scrollbar.grid_remove()
            self.canvas.yview_moveto(0)
