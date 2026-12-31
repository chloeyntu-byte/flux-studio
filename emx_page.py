"""Independent Tk EMX campaign workspace; all native work belongs to Campaign."""
import copy
import csv
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import em_solver
import runtime_config
from _vendor.vco_shared.uikit import fieldwork_tk as fw
import plot_theme
import ui_kit
import emx_history
from emx_history_panel import HistoryPanel, when_text as history_when
from emx_chart_pages import ChartPage, SHOWN, HIDDEN, MIN_TILE_HEIGHT, grid_columns
from emx_charts import FREQUENCY
from result_data import SRF_KEYS, self_resonance, srf_text
from emx_search import PIN_METRIC_COUNTS, check_pins, metric_key, metric_specs, parse_metric_key

INK, MUTED, LINE, PLOT_BG = fw.TEXT, fw.DIM, fw.LINE, fw.PLOT_BG
GRID = '#1B201D'                               # quiet grid lines on the plot background
METRICS = ('L', 'Q', 'Lp', 'Ls', 'k', 'Qp', 'Qs')
SERIES_COLORS = ('#F2C230', '#33D1DE', '#F28C4B', '#93D65E', '#EC5AA5', '#7FB5FF', '#B9A3F5', '#B7C2BB')
TABLE_MIN_HEIGHT = 170          # the results table keeps this when charts take more of the page
# result rows and their legend: background, text
ROW_COLORS = dict(fail=('#3B2220', '#F7C9C2'), infeasible=('#3A2D18', '#F3D9A6'), feasible=('#1B2B20', '#B5D3AF'), optimal=('#1F5130', '#DDF9D6'), pending=(fw.RAISED, fw.TEXT))
PIN_ERROR = fw.ERR
CUSTOM_PIN_NOTICE = 'This layout has custom leg pins: assign pins to every metric.'
# what the page says for stored values
MODE_TEXT = dict(single='Simulates the layout as drawn, once, with the EM settings above.',
                 sweep='Simulates every combination of the values below, to see how the results depend on them.',
                 optimize='Searches the ranges below for the layouts that reach your goals best.')
SECTION_TEXT = dict(
    single=dict(goals=('Limits to check (optional)', 'Marks whether the result meets your limits.  Not needed to run.')),
    sweep=dict(ranges=('Parameters to sweep', 'Everything without a range stays as drawn.'),
               goals=('Limits to check (optional)', 'Marks the results that meet your limits.  They do not change what is simulated.')),
    optimize=dict(ranges=('2  Search ranges', 'The optimizer may only use these values.  Everything else stays as drawn.'),
                  goals=('1  Goals and limits', 'Goals are improved, limits must be met.  At least one goal is needed.'),
                  optimizer=('3  Optimizer', 'How the search works and how long it runs.')))
SAMPLING_TEXT = dict(linear='Evenly spaced', log='Evenly spaced (log)', step='Fixed step', choices='List of values')
FREQUENCY_TEXT = dict(linear='Evenly spaced', count='Evenly spaced', log='Evenly spaced (log)', step='Fixed step', list='List', single='One frequency', adaptive='Adaptive sweep')
GOAL_TEXT = {'Objective': 'Goal', 'Constraint': 'Limit', 'maximize': 'as high as possible', 'minimize': 'as low as possible', 'target': 'close to a value',
             '<=': 'at most', '>=': 'at least', 'between': 'between'}
ALGORITHM_TEXT = dict(nsga2=('NSGA-II', 'Best for two or more goals: finds the whole trade-off curve.'),
                      de=('Differential evolution', 'Good for one goal and many parameters.'),
                      bayesian=('Bayesian', 'Fewest simulations: learns a model of the results.  Best with few parameters.'))
PLACEMENT_TEXT = dict(same='Same page', new='New page')
GOAL_HELP = 'The goal frequency must match a simulated frequency (EM settings).  Inductance targets are in pH.'
PIN_LABELS = {2: ('+', '\u2212'), 4: ('Pair 1 +', 'Pair 1 \u2212', 'Pair 2 +', 'Pair 2 \u2212')}
FMP_FEW_POINTS = 5
FMP_EARLY_EXIT_MS = 2500


def discovery_summary(result):
    """The EMX settings line after path detection: the chosen emx and its version / license state, any switch to
    another installed version, and where the process file comes from (what its CANDIDATE.json says is information only)."""
    result = result or {}
    parts = []
    if result.get('emx_executable'):
        version = result.get('emx_version')
        parts.append('EMX {}{}{}.'.format(result['emx_executable'], ' (version {})'.format(version) if version else '',
                                          '; ' + result['emx_license'] if result.get('emx_license') else ''))
    for warning in result.get('warnings') or []:
        if 'license self-check' in warning:
            parts.append(warning)
    process = result.get('process') or {}
    if process:
        parts.append(('Process file found automatically: {}.' if process.get('source') == 'auto' else 'Process file given by {}.').format(
            process.get('found_by')))
        if process.get('candidates'):
            parts.append('Also found: {}.'.format(', '.join(row['path'] for row in process['candidates'])))
        if process.get('status'):
            parts.append('Its status: {}{}.'.format(process['status'], ' - ' + process['note'].rstrip('.') if process.get('note') else ''))
    else:
        parts.append('Files found.')
    return ' '.join(parts)


def fmp_app_path(environ=None):
    """Parametric-model fitter launcher: FMP_APP (flux_config.sh), else ``scripts/fmp-app`` of the model fitter that
    comes with Flux, else of its folder beside Flux, else ``fmp-app`` on PATH; '' when none exists."""
    import shutil
    environ = os.environ if environ is None else environ
    value = environ.get('FMP_APP', '').strip()
    if value:
        value = os.path.expanduser(value)
        if os.sep not in value:
            # A bare command name (allowed by flux_config.sh) is looked up on PATH.
            found = shutil.which(value, path=environ.get('PATH', ''))
            return os.path.abspath(found) if found else value
        return value
    here = Path(__file__).resolve().parent
    import flux_quick
    for folder in [here / flux_quick.BUNDLED] + [here.parent / name for name in flux_quick.SIBLINGS]:   # as quick_model
        sibling = folder / 'scripts' / 'fmp-app'
        if sibling.is_file():
            return str(sibling)
    found = shutil.which('fmp-app', path=environ.get('PATH', ''))
    return os.path.abspath(found) if found else ''


def fmp_app_problem(path):
    """None when the launcher can run, otherwise a short reason."""
    if not path:
        return 'FMP_APP is not set and fmp-app was not found beside Flux or on PATH; set FMP_APP in flux_config.sh or put the model fitter beside Flux.'
    if not os.path.exists(path):
        return 'FMP_APP not found: %s' % path
    if not os.path.isfile(path) or not os.access(path, os.X_OK):
        return 'FMP_APP is not executable: %s' % path
    return None


def fmp_command(app, campaign_dir, technology=None):
    from emx_campaign import guess_process
    argv = [app, str(campaign_dir), '--from-flux']
    process = guess_process(technology)
    if process:
        argv += ['--process', process]
    return argv


def fmp_environment(environ=None):
    """The fitter runs its own Python: drop Flux's interpreter/Tk/Cadence library overrides."""
    from runtime_config import NATIVE_ISOLATION_KEYS
    env = dict(os.environ if environ is None else environ)
    for key in NATIVE_ISOLATION_KEYS:
        env.pop(key, None)
    env.setdefault('FMP_FLUX_ROOT', str(Path(__file__).resolve().parent))      # the Flux that starts it
    if os.access(sys.executable or '', os.X_OK):
        env.setdefault('FMP_DEFAULT_PYTHON', sys.executable)                   # used when python3 on PATH does not do
    return env


def launch_fmp(app, campaign_dir, technology=None, popen=None):
    """Start the fitter detached (own session); output goes to a log in the campaign folder."""
    campaign_dir = Path(campaign_dir)
    argv = fmp_command(app, campaign_dir, technology)
    log_path = campaign_dir / ('fmp-launch-%s.log' % time.strftime('%Y%m%d-%H%M%S'))
    with log_path.open('a', encoding='utf-8') as log:
        log.write('$ %s\n' % ' '.join(argv))
        log.flush()
        process = (popen or subprocess.Popen)(argv, cwd=str(campaign_dir), stdin=subprocess.DEVNULL, stdout=log,
                                              stderr=subprocess.STDOUT, start_new_session=True, close_fds=True,
                                              env=fmp_environment())
    return process, log_path, argv


def _metric_unit(key):
    """Display unit suffix for a metric or pin-assigned metric key."""
    return ' (nH)' if parse_metric_key(key)[0] in ('L', 'Lp', 'Ls') else ''


def _ghz_text(hertz):
    """'2.4 GHz' for a stored frequency in Hz; other text unchanged."""
    try:
        return '%.6g GHz' % (float(hertz) / 1e9)
    except (TypeError, ValueError):
        return str(hertz)


def _axis_label(label):
    """Chart axis text: '... @ 2400000000.0 Hz' reads '... @ 2.4 GHz'."""
    head, mark, tail = str(label).replace(' (dimensionless)', '').rpartition(' @ ')
    return '%s @ %s' % (head, _ghz_text(tail[:-3])) if mark and tail.endswith(' Hz') else str(label).replace(' (dimensionless)', '')


def _axis_text(axis):
    """One table cell for a parameter range: '6 – 10 · 3 points'."""
    if axis.get('sampling') == 'choices':
        text = ', '.join('auto' if v is None else str(v) for v in axis.get('values') or [])
    else:
        text = '%g – %g · %s' % (axis['minimum'], axis['maximum'], 'step %g' % axis['step'] if axis.get('sampling') == 'step' else '%s points' % axis.get('count'))
    return text


def _pair_numbers(axes, order=()):
    """{parameter: pair number} of the ranges that move together (a group with one member is not a pair)."""
    members = {}
    for name in sorted(axes, key=lambda n: (list(order).index(n) if n in order else len(order), n)):
        if axes[name].get('group'):
            members.setdefault(axes[name]['group'], []).append(name)
    pairs = [names for names in members.values() if len(names) > 1]
    return {name: number for number, names in enumerate(pairs, 1) for name in names}


def _pair_problem(fields, axes):
    """Why the paired ranges cannot move together, in the words of the parameter list, or None."""
    from emx_search import _axis_values
    members = {}
    for name, axis in axes.items():
        if axis.get('group') and name in fields:
            members.setdefault(axis['group'], []).append(name)
    for names in members.values():
        counts = [(fields[n].get('label', n), len(_axis_values(axes[n], fields[n]))) for n in names]
        if len({count for _label, count in counts}) > 1:
            return 'Paired parameters are swept point by point and need the same number of values: %s.' % (
                ', '.join('%s has %d' % item for item in counts))
    return None


# inductances are stored and written in nH; goal targets and limits are typed and listed in pH
def _scaled_text(text, factor):
    """``text`` (a number) times ``factor``; anything else stays as it is for the validation message."""
    try:
        value = float(str(text).strip())
    except ValueError:
        return str(text).strip()
    return '%.12g' % (value * factor) if math.isfinite(value) else str(text).strip()


def _value_unit(metric):
    """Unit written behind a goal value: inductances in pH, Q and k have none."""
    return 'pH' if str(metric).split('[')[0] in ('L', 'Lp', 'Ls') else ''


def _now_text(field, long=False):
    """The value a parameter has now; one that follows the coil: 'auto · 103.5' (each candidate gets its own)."""
    if field.get('current') is not None:
        return ui_kit.pretty(field['current'])
    text = 'automatic' if long else 'auto'
    if field.get('automatic') is not None:
        text += ' · ' + ui_kit.pretty(field['automatic'])
        if long:
            text += ' (coil edge + %g µm)' % field['auto']['margin']
    return text


def _suggested_range(field):
    """First proposal for a range: 20 % around the current value (whole steps for integers), inside the limits; a size
    that follows the coil: around the size drawn, clear of the coil."""
    drawn = field.get('automatic')
    if field.get('current') is None and drawn is not None:
        margin = field['auto']['margin']
        return '%g' % (drawn - margin / 2), '%g' % (drawn + margin)
    current = field.get('current')
    if isinstance(current, bool) or not isinstance(current, (int, float)):
        return '', ''
    low, high = (current - 1, current + 1) if field.get('type') == 'int' else (float('%.4g' % (current * .8)), float('%.4g' % (current * 1.2)))
    minimum, maximum = field.get('min'), field.get('max')
    low = max(low, minimum) if isinstance(minimum, (int, float)) else low
    high = min(high, maximum) if isinstance(maximum, (int, float)) else high
    return '%g' % low, '%g' % high


def _nice_ticks(low, high, count):
    """About ``count`` round values (1, 2, 2.5 or 5 times a power of ten apart) inside [low, high]."""
    span = high - low
    if not (math.isfinite(span) and span > 0):
        return []
    raw = span / max(1, count)
    power = 10. ** math.floor(math.log10(raw))
    step = power * next((f for f in (1, 2, 2.5, 5, 10) if f * power >= raw * .999), 10)
    first = math.ceil(low / step - 1e-9)
    return [0. if index == 0 else index * step for index in range(first, int(math.floor(high / step + 1e-9)) + 1)]


class MenuAction:
    """A menu entry with the small part of a button's interface the page uses (configure, cget, invoke)."""

    def __init__(self, menu, label, command, state='normal'):
        menu.add_command(label=label, command=command, state=state)
        self.menu, self.index, self.command = menu, menu.index('end'), command

    def configure(self, **options):
        if 'text' in options:
            options['label'] = options.pop('text')
        now = {key: str(self.menu.entrycget(self.index, key)) for key in options}
        if now.get('state') == 'active':             # Tk's word for an enabled entry under the pointer: writing 'normal'
            now['state'] = 'normal'                  # over it takes the entry from the pointer, and a click does nothing
        changed = {key: value for key, value in options.items() if now[key] != str(value)}
        if changed:                                  # an open menu is not redrawn for nothing
            self.menu.entryconfigure(self.index, **changed)

    def cget(self, key):
        return self.menu.entrycget(self.index, 'label' if key == 'text' else key)
    __getitem__ = cget

    def invoke(self):
        return self.menu.invoke(self.index)


def rule_conflicts(row):
    """Messages of the PDK width and spacing rules a result does not keep (its design accepts them as warnings)."""
    return list(dict.fromkeys(w['message'] for w in row.get('warnings') or [] if isinstance(w,dict) and w.get('message') and
                              re.search(r'(_spacing|_width)$',str(w.get('code') or ''))))


def solved_with(config):
    """'  Solved at ..., mesh ...' of a loaded run ('' when its record does not say)."""
    emx=(config or {}).get('emx') or {};points=[f/1e9 for f in emx.get('frequencies_hz') or [] if isinstance(f,(int,float))]
    parts=['%.4g–%.4g GHz, %d points' % (min(points),max(points),len(points)) if len(points)>1 else '%.4g GHz' % points[0]] if points else []
    if emx.get('edge_um'):parts.append('mesh %g µm' % emx['edge_um'])
    return '  Solved at %s.' % ', '.join(parts) if parts else ''


def leg_pin_ports(design):
    """Pins of custom leg pins the model fitter has no role for (it knows the coil's own terminals only)."""
    return [pin.get('name') for leg,pins in ((design or {}).get('leg_pins') or {}).items() for pin in pins or [] if pin.get('name')!=leg]


def _split_goal_line(line):
    """Split a goal line on commas outside ``[...]`` pin lists."""
    parts, depth, current = [], 0, ''
    for char in line:
        if char == '[': depth += 1
        elif char == ']': depth = max(0, depth-1)
        if char == ',' and depth == 0:
            parts.append(current.strip()); current = ''
        else: current += char
    parts.append(current.strip())
    return parts


def _same_goal(a, b):
    """Same metric key at the same frequency (pins distinguish goals)."""
    fa, fb = a['frequency_hz'], b['frequency_hz']
    return metric_key(a) == metric_key(b) and abs(fa-fb) <= max(abs(fa)*1e-12, 1e-12)


def _number(value, name, integer=False):
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValueError('%s must be a number.' % name)
    if not math.isfinite(n) or (integer and not n.is_integer()):
        raise ValueError('%s must be a finite %s.' % (name, 'integer' if integer else 'number'))
    return int(n) if integer else n


def _choice(text, field):
    kind = field.get('type') or ('enum' if field.get('options') or field.get('choices') else 'float')
    if text.strip().lower() in ('none', 'null') and field.get('optional'):
        return None
    if kind in ('bool', 'boolean'):
        if text.strip().lower() not in ('true', 'false'):
            raise ValueError('Boolean choices must be true or false.')
        return text.strip().lower() == 'true'
    if kind in ('enum', 'choice', 'select', 'string', 'str'):
        options = [x.get('id', x.get('value')) if isinstance(x, dict) else x for x in (field.get('options') or field.get('choices') or [])]
        if options and text not in options:
            raise ValueError('Choice %s is not allowed for %s.' % (text, field['name']))
        return text
    return _number(text, field['name'], kind == 'int')


def axis_from_editor(field, values):
    """Translate editor contents without silently coercing types."""
    sampling = values['sampling']
    axis = dict(name=field['name'], enabled=True, sampling=sampling, group=values.get('group', '').strip())
    if sampling == 'choices':
        axis['values'] = [_choice(s.strip(), field) for s in values.get('values', '').split(',') if s.strip()]
        if not axis['values']:
            raise ValueError('Enter at least one choice.')
    else:
        integer = field.get('type') == 'int'
        axis['minimum'] = _number(values.get('minimum'), 'Minimum', integer)
        axis['maximum'] = _number(values.get('maximum'), 'Maximum', integer)
        if sampling == 'step':
            axis['step'] = _number(values.get('step'), 'Step', integer)
        else:
            axis['count'] = _number(values.get('count'), 'Count', True)
    return axis


def frequency_list(start, stop, mode, amount):
    if mode == 'single':
        value = _number(start, 'Frequency')
        if value <= 0: raise ValueError('Frequency must be positive.')
        return [value]
    if mode == 'list':
        parts = str(start).replace(',', ' ').split()
        if not parts or len(parts) > 256: raise ValueError('Enter 1–256 frequencies.')
        values = [_number(part, 'Frequency') for part in parts]
        if any(value < 0 for value in values) or all(value == 0 for value in values):
            raise ValueError('Frequencies must be non-negative (0 Hz = DC allowed), with at least one positive value.')
        return values
    start, stop = _number(start, 'Start frequency'), _number(stop, 'Stop frequency')
    if start <= 0 or stop < start:
        raise ValueError('Frequency range must be positive and ordered.')
    if mode in ('count', 'linear', 'log'):
        count = _number(amount, 'Frequency count', True)
        if count < 1 or count > 256 or (count == 1 and start != stop):
            raise ValueError('Count must be 1–256; one point requires equal endpoints.')
        if mode == 'log' and count < 2: raise ValueError('Log sampling requires at least two points.')
        if mode == 'log':
            ratio=stop/start
            if math.isfinite(ratio):
                points=[start * ratio**(i/(count-1)) for i in range(count)]
            else:
                points=[math.exp(math.log(start) + (math.log(stop)-math.log(start))*i/(count-1)) for i in range(count)]
            points[0],points[-1]=start,stop
            return points
        return [start] if count == 1 else [start + (stop-start)*i/(count-1) for i in range(count)]
    if mode != 'step': raise ValueError('Unknown frequency mode.')
    step = _number(amount, 'Frequency step')
    if step <= 0:
        raise ValueError('Frequency step must be positive.')
    count = int(math.floor((stop-start)/step + 1e-12)) + 1
    if count > 256:
        raise ValueError('Frequency range exceeds 256 points.')
    return [start+i*step for i in range(count)]


SHARED_KEYS=('edge','thickness','via','parallel','timeout','freq_mode','freq_start','freq_stop','freq_amount','extra')
PROFILE_KEYS=('techfile','key','temperature','corner')      # fields several solver profiles show, each with its own values


def solver_frequencies(get,solver='emx'):
    """Solver frequencies in Hz from the page fields: EMX modes (Hz), or a profile's start:step:stop grid (GHz)."""
    if solver!='emx':
        return em_solver.profile(solver).grid_hz(_number(get('freq_start'),'Start (GHz)'),_number(get('freq_amount'),'Step (GHz)'),_number(get('freq_stop'),'Stop (GHz)'))
    return frequency_list(get('freq_values') if get('freq_mode')=='list' else get('freq_start'),get('freq_stop'),get('freq_mode'),get('freq_amount'))


class ScrollSettings(ttk.Frame):
    """Scrollable settings area, including at the application's minimum size."""
    def __init__(self, parent, padding=0):
        super().__init__(parent)
        self.canvas=tk.Canvas(self, bg=fw.PANEL, highlightthickness=0, bd=0)
        scroll=ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        self.canvas.pack(side='left',fill='both',expand=True);scroll.pack(side='right',fill='y')
        self.content=ttk.Frame(self.canvas,padding=padding)
        self.window=self.canvas.create_window(0,0,anchor='nw',window=self.content)
        self.last_size=None
        self._wheel_tag='SidebarWheel%s' % id(self)
        self._wheel_sequences=('<MouseWheel>','<Button-4>','<Button-5>')
        self._wheel_commands=[]
        self.content.bind('<Configure>',self._resize_content)
        self.canvas.bind('<Configure>',self._resize_canvas)

    def _resize_content(self,event):
        size=(event.width,event.height)
        if size != self.last_size:
            self.last_size=size;self.canvas.configure(scrollregion=self.canvas.bbox('all'))

    def _resize_canvas(self,event):
        if int(self.canvas.itemcget(self.window,'width') or 0) != event.width:
            self.canvas.itemconfigure(self.window,width=event.width)

    def install_wheel_bindings(self):
        tag=self._wheel_tag
        if not self._wheel_commands:
            def scroll(event):
                steps=(-1 if event.num==4 else 1) if event.num in (4,5) else (-1 if event.delta>0 else 1)
                self.canvas.yview_scroll(steps,'units')
                return 'break'
            for sequence in self._wheel_sequences:
                self._wheel_commands.append(self.bind_class(tag,sequence,scroll))
        def attach(widget):
            if isinstance(widget,(tk.Text,tk.Listbox,ttk.Treeview)):
                return
            tags=widget.bindtags()
            if tag not in tags:widget.bindtags((tag,)+tags)
            for child in widget.winfo_children():attach(child)
        attach(self)

    def destroy(self):
        if self._wheel_commands:
            for sequence in self._wheel_sequences:self.unbind_class(self._wheel_tag,sequence)
            # bind_class registers Tcl commands on the root, not on this frame.
            root=self._root()
            for command in self._wheel_commands:root.deletecommand(command)
            self._wheel_commands=[]
        super().destroy()


class Plot(tk.Canvas):
    """Draw only measured points; pan and zoom do not alter data."""
    def __init__(self, parent, select):
        super().__init__(parent, background=PLOT_BG, highlightthickness=1, highlightbackground=LINE)
        self.family = ui_kit.fonts(self)['body'][0] if isinstance(ui_kit.fonts(self)['body'], tuple) else 'liberation sans'
        self.select = select
        self.points = []
        self.view = None
        self.manual_view = False
        self.drag = None
        self.bind('<Configure>', lambda e: self.draw())
        self.bind('<ButtonPress-1>', self.press)
        self.bind('<B1-Motion>', self.pan)
        self.bind('<ButtonRelease-1>', self.release)
        self.bind('<Motion>', self.hover)
        self.bind('<MouseWheel>', self.wheel)
        self.bind('<Button-4>', self.wheel)
        self.bind('<Button-5>', self.wheel)
        self.readout = tk.StringVar(value='')
        self.moved = False
        self.highlight = None
        self.x_grid=[]; self.y_grid=[]; self.surface_points=[]; self.triangles=[]; self.zlabel=''; self.surface_axes=None; self.azimuth=-.7; self.elevation=.5; self.surface_zoom=1.; self.surface_screen=[]
        self.xlabel = ''; self.ylabel = ''; self.chart_type='line'; self.x_ticks=[]; self.y_ticks=[]; self.breaks=set(); self.color_label=''; self.color_values={}; self.color_range=None; self.top_margin=28
        self.markers=True; self.empty_text='No measured data'

    def set_points(self, points, xlabel, ylabel):
        axes_changed = self.xlabel != xlabel or self.ylabel != ylabel
        changed = self.points != points or axes_changed
        self.points, self.xlabel, self.ylabel = points, xlabel, ylabel
        if axes_changed or not points or (changed and not self.manual_view): self.reset()
        else: self.draw()

    def reset(self):
        self.azimuth=-.7; self.elevation=.5; self.surface_zoom=1.
        self.manual_view = False
        finite = [(p[0], p[1]) for p in self.points if math.isfinite(p[0]) and math.isfinite(p[1])]
        if finite:
            xs, ys = zip(*finite)
            if self.chart_type=='heatmap' and self.x_grid and self.y_grid:
                xb=self._grid_edges(self.x_grid);yb=self._grid_edges(self.y_grid)
                self.view=[xb[0],xb[-1],yb[0],yb[-1]];self.draw();return
            dx, dy = max(xs)-min(xs), max(ys)-min(ys)
            dx, dy = dx or max(abs(xs[0])*.1, 1), dy or max(abs(ys[0])*.1, 1)
            self.view = [min(xs)-dx*.08, max(xs)+dx*.08, min(ys)-dy*.08, max(ys)+dy*.08]
        else:
            self.view = None
        self.draw()

    def xy(self, x, y):
        a,b,c,d = self.view
        w,h = max(1,self.winfo_width()-85), max(1,self.winfo_height()-self.top_margin-40)
        return 65+(x-a)/(b-a)*w, self.top_margin+(d-y)/(d-c)*h

    @staticmethod
    def _grid_edges(grid):
        values=sorted(set(grid))
        if len(values)==1:
            half=max(abs(values[0])*.05,.5)
            return [values[0]-half,values[0]+half]
        mids=[(a+b)/2 for a,b in zip(values,values[1:])]
        return [values[0]-(mids[0]-values[0])]+mids+[values[-1]+(values[-1]-mids[-1])]

    def _cell_bounds(self,x,y):
        xs=sorted(set(self.x_grid));ys=sorted(set(self.y_grid))
        if x not in xs or y not in ys:return None
        xi=xs.index(x);yi=ys.index(y);xe=self._grid_edges(xs);ye=self._grid_edges(ys)
        p=self.xy(xe[xi],ye[yi]);q=self.xy(xe[xi+1],ye[yi+1])
        return (p[0],q[1],q[0],p[1])

    def draw(self):
        self.delete('all')
        w,h = self.winfo_width(), self.winfo_height()
        if self.chart_type == 'surface':
            self.draw_surface()
            return
        if not self.view:
            self.create_text(w/2,h/2,text=self.empty_text, fill=MUTED)
            return
        self.create_rectangle(65,self.top_margin,max(66,w-20),max(self.top_margin+1,h-40),outline=LINE)
        a,b,c,d = self.view
        for value in () if self.x_ticks else _nice_ticks(a,b,max(2,(w-85)//90)):
            x,_=self.xy(value,c)
            self.create_line(x,self.top_margin,x,h-40,fill=GRID,tags=('grid',));self.create_text(x,h-28,text='%.6g' % value,fill=MUTED,font=(self.family,8))
        for value in () if self.y_ticks else _nice_ticks(c,d,max(2,(h-self.top_margin-40)//36)):
            _,y=self.xy(a,value)
            self.create_line(65,y,w-20,y,fill=GRID,tags=('grid',));self.create_text(58,y,text='%.6g' % value,fill=MUTED,anchor='e',font=(self.family,8))
        for value,label in self.x_ticks:
            x,_=self.xy(value,c)
            if 65 <= x <= w-20:self.create_text(x,h-25,text=str(label),fill=INK,font=(self.family,8))
        for value,label in self.y_ticks:
            _,y=self.xy(a,value)
            if self.top_margin <= y <= h-40:self.create_text(58,y,text=str(label),fill=INK,anchor='e',font=(self.family,8))
        if self.color_label and self.color_range:
            lo,hi=self.color_range;left=max(70,w-190);right=max(left+20,w-25)
            for i in range(40):
                t=i/39; shade=plot_theme.value_color(t if hi != lo else .5)
                x=left+(right-left)*i/40;self.create_rectangle(x,5,left+(right-left)*(i+1)/40+1,13,fill=shade,outline=shade)
            self.create_text(left,15,text='%.5g' % lo,fill=INK,anchor='nw',font=(self.family,8))
            self.create_text(right,15,text='%.5g' % hi,fill=INK,anchor='ne',font=(self.family,8))
            self.create_text((left+right)/2,27,text=_axis_label(self.color_label),fill=INK,anchor='n',font=(self.family,8))
        self.create_text(w/2,h-8,text=_axis_label(self.xlabel),fill=INK,font=(self.family,9))
        self.create_text(4,3,text=_axis_label(self.ylabel),fill=INK,anchor='nw',font=(self.family,9))
        last = {}
        selected_series={p[3] for p in self.points if p[2]==self.highlight}
        for x,y,ident,series,color in self.points:
            if not (math.isfinite(x) and math.isfinite(y)):continue
            px,py=self.xy(x,y)
            if not (65 <= px <= w-20 and self.top_margin <= py <= h-40):
                last.pop(series,None);continue
            if self.chart_type == 'line' and series in last and ident not in self.breaks and (ident,x) not in self.breaks:
                self.create_line(*last[series],px,py,fill=color,width=3 if series in selected_series else 1)
            last[series]=(px,py)
        ordered=sorted(enumerate(self.points),key=lambda pair:(pair[1][2]==self.highlight,-pair[0] if self.chart_type=='heatmap' else pair[0]))
        for _,(x,y,ident,series,color) in ordered:
            if not (math.isfinite(x) and math.isfinite(y)):continue
            px,py=self.xy(x,y)
            if self.chart_type != 'heatmap' and not (65 <= px <= w-20 and self.top_margin <= py <= h-40):continue
            radius=5 if ident == self.highlight else 3
            if self.chart_type == 'heatmap':
                cell=self._cell_bounds(x,y)
                if cell:
                    x0,y0,x1,y1=cell;x0=max(65,x0);y0=max(self.top_margin,y0);x1=min(w-20,x1);y1=min(h-40,y1)
                    if x1>x0 and y1>y0:self.create_rectangle(x0,y0,x1,y1,fill=color,outline=INK if ident == self.highlight else PLOT_BG,width=2 if ident == self.highlight else 1)
            elif self.markers or self.chart_type!='line':self.create_oval(px-radius,py-radius,px+radius,py+radius,fill=color,outline=INK if ident == self.highlight else '')
        if self.chart_type == 'heatmap':
            # Match the last painted tile: normally the first candidate at a
            # coordinate, or the selected candidate when cycling duplicates.
            visible={}
            for _,point in ordered:visible[(point[0],point[1])]=point
            for x,y,ident,series,color in visible.values():
                value=self.color_values.get(str(ident));cell=self._cell_bounds(x,y)
                if cell is None or not isinstance(value,(int,float)) or not math.isfinite(value):continue
                x0,y0,x1,y1=cell
                if x0 < 65 or y0 < self.top_margin or x1 > w-20 or y1 > h-40:continue
                # Negative font sizes are pixels and do not grow with Tk DPI.
                font_size=max(7,min(12,int((y1-y0)*.35)))
                label='%.4g' % value
                rgb=self.winfo_rgb(color)
                def linear(channel):
                    channel=channel/65535.0
                    return channel/12.92 if channel <= .04045 else ((channel+.055)/1.055)**2.4
                luminance=.2126*linear(rgb[0])+.7152*linear(rgb[1])+.0722*linear(rgb[2])
                self.create_text((x0+x1)/2,(y0+y1)/2,text=label,
                    fill='#101820' if luminance > .179 else '#ffffff',
                    font=(self.family,-font_size,'bold'),tags=('heatmap_value','heatmap_value:'+str(ident)))

    def draw_surface(self):
        w,h=self.winfo_width(),self.winfo_height()
        pts=self.surface_points
        self.surface_screen=[]
        if not pts:
            self.create_text(w/2,h/2,text='No measured data',fill=MUTED)
            return
        ranges=[]
        for key in ('x','y','z'):
            values=[p[key] for p in pts];lo=min(values);hi=max(values)
            ranges.append((lo,hi))
        ca,sa=math.cos(self.azimuth),math.sin(self.azimuth)
        ce,se=math.cos(self.elevation),math.sin(self.elevation)
        # Fit the rotated unit cube within a plot rectangle that reserves
        # room for axis labels and the independent colour scale.
        corners=[(ca*x-sa*y, -ce*z+se*(sa*x+ca*y))
                 for x in (-1,1) for y in (-1,1) for z in (-1,1)]
        u0,u1=min(p[0] for p in corners),max(p[0] for p in corners)
        v0,v1=min(p[1] for p in corners),max(p[1] for p in corners)
        left,right=70,max(71,w-100);top,bottom=45,max(46,h-45)
        scale=max(1,min((right-left)/(u1-u0),(bottom-top)/(v1-v0))*.94)*self.surface_zoom
        cx=(left+right)/2-scale*(u0+u1)/2;cy=(top+bottom)/2-scale*(v0+v1)/2
        def project(x,y,z):
            a=ca*x-sa*y; b=sa*x+ca*y
            return (cx+scale*a,cy+scale*(-ce*z+se*b),ce*b+se*z)
        for p in pts:
            xyz=[(p[k]-lo)/(hi-lo)*2-1 if hi!=lo else 0 for k,(lo,hi) in zip(('x','y','z'),ranges)]
            self.surface_screen.append(project(*xyz))
        lo,hi=ranges[2]
        def shade(z):
            t=(z-lo)/(hi-lo) if hi!=lo else .5
            return plot_theme.value_color(t)
        valid=[t for t in self.triangles if len(t)==3 and all(isinstance(i,int) and 0<=i<len(pts) for i in t)]
        for tri in sorted(valid,key=lambda t:sum(self.surface_screen[i][2] for i in t)):
            coords=[v for i in tri for v in self.surface_screen[i][:2]]
            self.create_polygon(*coords,fill=shade(sum(pts[i]['z'] for i in tri)/3),outline='#4A524D',tags=('mesh',))
        def short_label(label):
            label=label.replace(' (dimensionless)','')
            head,sep,tail=label.rpartition(' @ ')
            if sep and tail.endswith(' Hz'):
                try:return '%s @ %.6g GHz' % (head,float(tail[:-3])/1e9)
                except ValueError:pass
            return label
        def bounded_text(x,y,**options):
            item=self.create_text(x,y,**options);box=self.bbox(item)
            if box:
                dx=max(0,3-box[0])+min(0,w-3-box[2]);dy=max(0,3-box[1])+min(0,h-3-box[3])
                self.move(item,dx,dy)
            return item
        origin=project(-1,-1,-1)
        for axis,(endpoint,label) in enumerate((((1,-1,-1),self.xlabel),((-1,1,-1),self.ylabel),((-1,-1,1),self.zlabel))):
            end=project(*endpoint)
            self.create_line(origin[0],origin[1],end[0],end[1],fill=INK,arrow='last')
            for i in range(3):
                t=i/2;pos=[-1.,-1.,-1.];pos[axis]=-1+2*t;tick=project(*pos)
                self.create_line(tick[0]-3,tick[1]+3,tick[0]+3,tick[1]-3,fill=INK)
                value=ranges[axis][0]+t*(ranges[axis][1]-ranges[axis][0])
                ox,oy=((0,12),(-12,7),(-14,-2))[axis]
                bounded_text(tick[0]+ox,tick[1]+oy,text='%.4g' % value,fill=MUTED,font=(self.family,8))
            bounded_text(end[0],end[1]-12,text=short_label(label),width=max(50,min(160,w//4)),fill=INK,anchor='s',font=(self.family,9))
        for i in sorted(range(len(pts)),key=lambda i:(str(pts[i]['id'])==self.highlight,self.surface_screen[i][2])):
            x,y,_=self.surface_screen[i];sel=str(pts[i]['id'])==self.highlight;r=6 if sel else 4
            self.create_oval(x-r,y-r,x+r,y+r,fill=shade(pts[i]['z']),outline=INK if sel else PLOT_BG,width=2 if sel else 1,tags=('surface_point',))
        left=max(5,w-72);top=55;bottom=max(top+20,h-70)
        for i in range(40):
            t=i/39;c=shade(lo+(hi-lo)*t);y=bottom-(bottom-top)*i/40
            self.create_rectangle(left,y-(bottom-top)/40,left+10,y+1,fill=c,outline=c)
        self.create_text(left+14,top,text='%.5g' % hi,fill=INK,anchor='w',font=(self.family,8))
        self.create_text(left+14,bottom,text='%.5g' % lo,fill=INK,anchor='w',font=(self.family,8))
        bounded_text(left,10,text=short_label(self.zlabel),width=68,fill=INK,anchor='nw',font=(self.family,8))
        if not valid:self.create_text(w/2,h-18,text='Measured point cloud (no surface)' ,fill=MUTED,font=(self.family,8))

    def nearest(self, event):
        if self.chart_type == 'surface':
            candidates=[((xy[0]-event.x)**2+(xy[1]-event.y)**2,i) for i,xy in enumerate(self.surface_screen)]
            if not candidates:return None
            distance,i=min(candidates)
            p=self.surface_points[i]
            return (p['x'],p['y'],str(p['id']),0,'') if distance<=100 else None
        if not self.view: return None
        if self.chart_type=='heatmap':
            hits=[]
            for p in self.points:
                bounds=self._cell_bounds(p[0],p[1])
                if bounds and bounds[0]<=event.x<=bounds[2] and bounds[1]<=event.y<=bounds[3] and 65<=event.x<=self.winfo_width()-20 and self.top_margin<=event.y<=self.winfo_height()-40:hits.append(p)
            return next((p for p in hits if p[2]==self.highlight),hits[0] if hits else None)
        candidates=[];last={}
        for p in self.points:
            if not (math.isfinite(p[0]) and math.isfinite(p[1])): continue
            x,y=self.xy(p[0],p[1]); candidates.append(((x-event.x)**2+(y-event.y)**2,p))
            if self.chart_type == 'line' and p[3] in last and p[2] not in self.breaks and (p[2],p[0]) not in self.breaks:
                x0,y0=last[p[3]];dx=x-x0;dy=y-y0;length=dx*dx+dy*dy
                t=max(0,min(1,((event.x-x0)*dx+(event.y-y0)*dy)/length)) if length else 0
                candidates.append(((x0+t*dx-event.x)**2+(y0+t*dy-event.y)**2,p))
            last[p[3]]=(x,y)
        if not candidates: return None
        distance,p=min(candidates,key=lambda z:(z[0],z[1][2]!=self.highlight))
        return p if distance <= 100 else None

    def hover(self,event):
        p=self.nearest(event)
        label=('%s: %.7g, %.7g' % (p[2],p[0],p[1])) if p else ''
        if p and p[2] in self.color_values:label+=' · %s = %.7g' % (self.color_label,self.color_values[p[2]])
        if p and self.chart_type=='heatmap':
            count=sum(1 for q in self.points if q[:2]==p[:2])
            if count>1:label+=' · %s overlapping candidates' % count
        self.readout.set(label)

    def press(self,event):
        self.drag=(event.x,event.y,(self.azimuth,self.elevation)) if self.chart_type=='surface' and self.surface_points else ((event.x,event.y,copy.copy(self.view)) if self.view else None)
        self.moved=False

    def pan(self,event):
        if not self.drag:return
        x,y,v=self.drag
        if self.chart_type=='surface':
            self.moved=abs(event.x-x)+abs(event.y-y)>3
            if self.moved:
                self.azimuth=v[0]+(event.x-x)*.01;self.elevation=max(-1.5,min(1.5,v[1]+(event.y-y)*.01));self.manual_view=True;self.draw()
            return
        dx=(event.x-x)*(v[1]-v[0])/max(1,self.winfo_width()-85)
        dy=(event.y-y)*(v[3]-v[2])/max(1,self.winfo_height()-self.top_margin-40)
        self.view=[v[0]-dx,v[1]-dx,v[2]+dy,v[3]+dy]
        self.moved = abs(event.x-x)+abs(event.y-y)>3
        if self.moved: self.manual_view = True
        self.draw()

    def release(self,event):
        if not self.moved:
            p=self.nearest(event)
            if p:
                if self.chart_type=='heatmap':
                    matches=[q[2] for q in self.points if q[:2]==p[:2]]
                    if len(matches)>1 and self.highlight in matches:p=next(q for q in self.points if q[:2]==p[:2] and q[2]==matches[(matches.index(self.highlight)+1)%len(matches)])
                self.select(p[2])
        self.drag=None

    def wheel(self,event):
        if self.chart_type=='surface' and self.surface_points:
            self.surface_zoom=max(.35,min(4.,self.surface_zoom*(1.25 if getattr(event,'num',0)==4 or getattr(event,'delta',0)>0 else .8)));self.manual_view=True;self.draw();return 'break'
        if self.view:
            f=.8 if getattr(event,'num',0)==4 or getattr(event,'delta',0)>0 else 1.25
            a,b,c,d=self.view; x=(a+b)/2; y=(c+d)/2
            self.view=[x+(a-x)*f,x+(b-x)*f,y+(c-y)*f,y+(d-y)*f]; self.manual_view=True; self.draw()
        return 'break'


class EMXPage(ttk.Frame):
    _active_solver='emx'
    def __init__(self, parent, get_source, workspace=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.get_source=get_source; self.get_workspace=workspace      # where the history lives before a layout is valid
        # history_id: the record the results on screen belong to; history_listed: the workspace whose list is shown
        self._history_id=None; self._history_line={}; self._history_ws=None; self._history_listed=None
        self._history_queue=queue.Queue(); self._history_generation=0
        self.source=None; self.source_model=None; self.auto_output=None; self.campaign=None; self.rows={}; self.pareto_ids=[]
        self.axes={}; self.active_field=None; self._after=None; self._plot_after=None; self._fit_after=None; self._close_callback=None
        self._load_queue=queue.Queue();self._loading=False;self._load_generation=0
        self._hydrate_tasks=queue.Queue();self._hydrate_done=queue.Queue();self._hydrate_state={};self._hydrate_serial=0
        tasks=self._hydrate_tasks;done=self._hydrate_done
        def hydrate_worker():
            from result_data import hydrate_row
            while True:
                task=tasks.get()
                if task is None:return
                revision,ident,serial,signature,row,specs=task
                done.put((revision,ident,serial,signature,hydrate_row(row,specs)))
        threading.Thread(target=hydrate_worker,daemon=True).start()
        self._result_queue=queue.Queue();self._result_worker=None;self._result_cancel=None;self._result_revision=0;self._fit_tabs=[];self._pre_fit_tab_states={}
        self._video_active = False
        self._video_progress = queue.Queue(maxsize=1)
        self._discovery_queue=queue.Queue();self._discovery_generation=0;self._auto_paths={};self._discovery_identity=None
        self._discovery_request=None
        self.last_completed=0;self.last_total=None
        self.sort_column=None;self.sort_reverse=False;self._legend_signature=None;self.charts=[];self.chart_pages=[];self._chart_counter=0;self._chart_action=None
        self._build()
        self._poll()

    @property
    def is_running(self):
        return bool(self.campaign and self.campaign.is_running)

    def _build(self):
        self.rowconfigure(1,weight=1);self.columnconfigure(1,weight=1)
        self._make_variables()
        self._build_toolbar()
        left=ttk.Frame(self,width=388);left.grid(row=1,column=0,sticky='nsew',padx=(16,16));left.grid_propagate(False);self.left_panel=left
        left.rowconfigure(0,weight=1);left.columnconfigure(0,weight=1)
        self.sidebar=ScrollSettings(left);self.sidebar_scroll=self.sidebar;self.section_widgets={};self.sidebar.grid(row=0,column=0,sticky='nsew')
        settings=self.sidebar.content
        self._build_source(settings)
        self._build_ranges(self._settings_card(settings,'ranges','Ranges'))
        self._build_goals(self._settings_card(settings,'goals','Goals and limits'))
        self._build_optimizer(self._settings_card(settings,'optimizer','Optimizer'))
        self.history_panel=HistoryPanel(settings,self.load_history,self.delete_history);self.history_panel.pack(fill='x',pady=(0,12))
        self._build_results()
        self._build_footer()
        self._build_settings_window()
        self.sidebar.install_wheel_bindings()
        self.objectives.bind('<FocusOut>',self._goal_text_changed)
        self.constraints.bind('<FocusOut>',self._goal_text_changed)
        self._install('emx')
        self._goal_refresh_frequencies()
        for key in ('freq_start','freq_stop','freq_mode','freq_amount','freq_values'):
            self.v[key].trace_add('write',lambda *args:(self._goal_refresh_frequencies(),self._refresh_chart_choices()))
        for key in ('population','generations'):self.opt[key].trace_add('write',lambda *args:self._update_start_label())
        self.mode.trace_add('write',lambda *args:self._mode_changed())
        self._mode_changed()
        self._result_buttons_update()

    def _make_variables(self):
        defaults=dict(edge='0.5',thickness='0.5',via='0.5',freq_start='1e9',freq_stop='3e9',freq_mode='linear',freq_amount='3',freq_values='1e9 2e9 3e9',extra='--3d=-*',parallel='2',memory='1024',timeout='1800',concurrency='2',output='',emx_executable='',process_file='',layer_map='')
        profile_values={name:item.page_values() for name,item in em_solver.profiles().items()}
        for values in profile_values.values():
            for key,value in values.items():defaults.setdefault(key,value)
        for submission in em_solver.submissions().values():
            for field in submission.fields:
                key=submission.prefix+'_'+field[0];defaults[key]=em_solver.user_default(key)
        defaults.setdefault('discrete','')
        self.v={k:tk.StringVar(value=v) for k,v in defaults.items()};self.three_d=tk.BooleanVar(value=False);self.cleanup=tk.BooleanVar(value=False)
        self.equal_current=tk.BooleanVar(value=False)
        self.solver_var=tk.StringVar(value='emx');self.run_mode=tk.StringVar(value='local');self._active_solver='emx'
        self._store={'emx':None}
        for name,item in em_solver.profiles().items():
            self._store[name]=dict(item.page_defaults,**{key:profile_values[name][key] for key in PROFILE_KEYS if key in profile_values[name]})
        self.mode=tk.StringVar(value='sweep')
        self.opt={k:tk.StringVar(value=v) for k,v in dict(algorithm='nsga2',population='12',generations='3',seed='1').items()}
        self.video_fps=tk.StringVar(value='8')
        self.source_text=tk.StringVar(value='No layout yet.')
        self.pin_text=tk.StringVar(value='Pins: draw a layout first.')
        self.estimate=tk.StringVar(value='')
        self._combinations=None;self._files_problem='';self._auto_chart=False
        self._layer_queue=queue.Queue();self._layer_generation=0
        self._fmp_processes=[];self.use_candidate=None

    def _build_toolbar(self):
        bar=ttk.Frame(self,padding=(16,12,16,12));bar.grid(row=0,column=0,columnspan=2,sticky='ew')
        bar.columnconfigure(3,weight=1)
        self.mode_switch=ui_kit.Segmented(bar,self.mode,[('single','Single run','Simulate the layout as drawn, once.'),
            ('sweep','Sweep','Simulate every combination of the parameter values you choose.'),
            ('optimize','Optimize','Let an optimizer search the parameter ranges for the best results.')])
        self.mode_switch.grid(row=0,column=0,sticky='w')
        self.settings_btn=ttk.Button(bar,text='EM settings…',command=self.open_settings);self.settings_btn.grid(row=0,column=1,padx=(16,10))
        ui_kit.Tooltip(self.settings_btn,'Solver, frequencies, mesh accuracy, files and where the jobs run.')
        self.settings_summary=tk.StringVar(value='')
        self.summary_label=ttk.Label(bar,textvariable=self.settings_summary,style='Muted.TLabel',cursor='hand2');self.summary_label.grid(row=0,column=2,sticky='w')
        self.summary_label.bind('<Button-1>',lambda e:self.open_settings())
        more=ttk.Menubutton(bar,text='More',style='Bar.TMenubutton');more.grid(row=0,column=4,padx=(0,8))
        menu=tk.Menu(more,tearoff=False);more.configure(menu=menu);self.more_menu=menu
        self.load_results_btn=MenuAction(menu,'Open earlier results…',self.load_results)
        MenuAction(menu,'Load run settings…',self.load_settings);MenuAction(menu,'Save run settings…',self.save_settings)
        menu.add_separator()
        self.fmp_btn=MenuAction(menu,'Fit parametric model',self.fit_parametric_model,'disabled')
        self.fmp_note=tk.StringVar(value='')
        self.video_btn=MenuAction(menu,'Export optimization video',self.export_video,'disabled')
        self.video_play_btn=MenuAction(menu,'Play optimization video',self.play_video,'disabled')
        speed=tk.Menu(menu,tearoff=False)
        for value in ('4','8','15','30'):speed.add_radiobutton(label=value+' frames per second',value=value,variable=self.video_fps)
        menu.add_cascade(label='Video speed',menu=speed)
        menu.add_separator()
        MenuAction(menu,'Run log',self.show_log)
        self.stop_btn=ttk.Button(bar,text='Stop',command=self.stop,state='disabled',style='Danger.TButton');self.stop_btn.grid(row=0,column=5,padx=(0,8));self.stop_btn.grid_remove()
        self.start_btn=ttk.Button(bar,text='Start',command=self.start,style='Primary.TButton');self.start_btn.grid(row=0,column=6)

    def _build_source(self,parent):
        """The layout every run starts from; it follows the Layout page."""
        box=ttk.Frame(parent);box.pack(fill='x',pady=(0,12));box.columnconfigure(0,weight=1)
        self.mode_help=tk.StringVar(value='')
        ttk.Label(box,textvariable=self.mode_help,style='Note.TLabel',wraplength=350,justify='left').grid(row=0,column=0,columnspan=2,sticky='w',pady=(0,8))
        self.source_label=ttk.Label(box,textvariable=self.source_text,wraplength=290,justify='left');self.source_label.grid(row=1,column=0,sticky='w')
        ui_kit.Tooltip(self.source_label,self.pin_text.get)
        refresh=ttk.Button(box,text='Refresh',style='Link.TButton',command=self.refresh_source);refresh.grid(row=1,column=1,sticky='ne')
        ui_kit.Tooltip(refresh,'Take the current layout from the Layout page again.  This also happens when you open this page and at every start.')

    def _build_ranges(self,body):
        self.parameter_tab=body;body.columnconfigure(0,weight=1)
        holder=ttk.Frame(body);holder.grid(row=1,column=0,sticky='nsew');holder.columnconfigure(0,weight=1)
        self.field_tree=ttk.Treeview(holder,columns=('current','vary','pair'),show='tree headings',selectmode='extended',height=7)
        self.field_tree.heading('#0',text='Parameter',anchor='w');self.field_tree.heading('current',text='Now',anchor='w');self.field_tree.heading('vary',text='Values to try',anchor='w');self.field_tree.heading('pair',text='Pair',anchor='center')
        self.field_tree.column('#0',width=156);self.field_tree.column('current',width=52,stretch=False);self.field_tree.column('vary',width=112);self.field_tree.column('pair',width=40,stretch=False,anchor='center')
        ttk.Style(self).configure('Fields.Treeview',indent=0);self.field_tree.configure(style='Fields.Treeview')
        self.field_tree.tag_configure('varied',foreground=ui_kit.ACCENT)
        self.field_tree.grid(row=0,column=0,sticky='nsew');sb=ttk.Scrollbar(holder,command=self.field_tree.yview);sb.grid(row=0,column=1,sticky='ns');self.field_tree.configure(yscrollcommand=sb.set)
        self.field_tree.bind('<<TreeviewSelect>>',self._selected_field)
        self.edit={k:tk.StringVar(value=v) for k,v in dict(sampling='linear',minimum='',maximum='',count='3',step='',values='').items()}
        self.edit_title=tk.StringVar(value='Select a parameter above to give it a range.')
        ttk.Label(body,textvariable=self.edit_title,style='Muted.TLabel',wraplength=350,justify='left').grid(row=2,column=0,sticky='w',pady=(8,2))
        editor=ttk.Frame(body);editor.grid(row=3,column=0,sticky='ew');editor.columnconfigure(0,weight=1);editor.columnconfigure(1,minsize=180)
        self.range_editor=editor;self.range_rows={}
        def line(row,key,label,widget,help):
            name=ttk.Label(editor,text=label);name.grid(row=row,column=0,sticky='w',pady=2);widget.grid(row=row,column=1,sticky='ew',pady=2)
            ui_kit.Tooltip(name,help);ui_kit.Tooltip(widget,help);self.range_rows[key]=(name,widget)
        self.sampling=ui_kit.ChoiceBox(editor,self.edit['sampling'],values=('linear','log','step','choices'),show=lambda v:SAMPLING_TEXT.get(v,v),width=8)
        line(0,'sampling','How to choose values',self.sampling,'Evenly spaced: a number of points between two ends.  Fixed step: from one end in steps.  List: exactly the values you type.')
        for row,(key,label,help) in enumerate((('minimum','From','Smallest value.'),('maximum','To','Largest value.'),('count','Number of points','How many values, both ends included.'),
                                               ('step','Step','Distance between neighbouring values.'),('values','Values','Separate the values with commas.')),1):
            entry=ttk.Entry(editor,textvariable=self.edit[key],width=8);entry.bind('<Return>',lambda e:self.set_axis());line(row,key,label,entry,help)
        self.edit['sampling'].trace_add('write',lambda *args:self._show_range_rows())
        buttons=ttk.Frame(body);buttons.grid(row=4,column=0,sticky='ew',pady=(8,0))
        self.vary_btn=ttk.Button(buttons,text='Use this range',command=self.set_axis);self.vary_btn.pack(side='left')
        self.fix_btn=ttk.Button(buttons,text='Keep fixed',command=self.remove_axis);self.fix_btn.pack(side='left',padx=8)
        self.pair_btn=ttk.Button(buttons,text='Pair',command=self.toggle_pair);self.pair_btn.pack(side='left')
        ui_kit.Tooltip(self.pair_btn,self._pair_help)
        self.pair_note=tk.StringVar(value='')
        self.pair_label=ttk.Label(body,textvariable=self.pair_note,style='Muted.TLabel',wraplength=350,justify='left');self.pair_label.grid(row=6,column=0,sticky='w')
        ttk.Label(body,textvariable=self.estimate,style='Muted.TLabel',wraplength=350,justify='left').grid(row=5,column=0,sticky='w',pady=(8,0))
        self._show_range_rows()

    def _show_range_rows(self):
        """Only the inputs of the chosen sampling are shown."""
        chosen=bool(self.field_tree.selection())
        used={'linear':('minimum','maximum','count'),'log':('minimum','maximum','count'),'step':('minimum','maximum','step'),'choices':('values',)}.get(self.edit['sampling'].get(),())
        for key,widgets in self.range_rows.items():
            show=chosen and (key=='sampling' or key in used)
            for widget in widgets:widget.grid() if show else widget.grid_remove()
        if hasattr(self,'vary_btn'):
            for button in (self.vary_btn,self.fix_btn,self.pair_btn):button.configure(state='normal' if chosen else 'disabled')
            self.pair_btn.configure(text='Unpair' if self._selection_pair() else 'Pair')

    def _selection_pair(self):
        """The pair every selected parameter belongs to, or None."""
        ids=self.field_tree.selection();numbers=_pair_numbers(self.axes,self.field_tree.get_children())
        found={numbers.get(name) for name in ids}
        return found.pop() if len(found)==1 else None

    def _pair_help(self):
        if self._selection_pair():return 'Take the selected parameters out of their pair; their ranges then form every combination.'
        return 'Ctrl+click two or more parameters that have ranges with the same number of values: they are then swept together (first with first, second with second).'

    def toggle_pair(self):
        """Pair the selected ranges, or take them out of the pair they are all in."""
        if not self.source:return
        ids=self.field_tree.selection()
        if not ids:return
        fields={f['name']:f for f in self.source['fields']};label=lambda name:fields[name].get('label',name)
        proposed=copy.deepcopy(self.axes)
        try:
            if self._selection_pair():
                for name in ids:proposed[name]['group']=''
            else:
                if len(ids)<2:raise ValueError('Select two or more parameters with Ctrl+click, then press Pair.')
                missing=[label(n) for n in ids if n not in proposed]
                if missing:raise ValueError('Give %s a range first (Use this range), then pair.' % ' and '.join(missing))
                # Pairs that share a parameter with the selection become one.
                groups={proposed[n].get('group') for n in ids}-{None,''}
                names=set(ids)|{n for n,axis in proposed.items() if axis.get('group') in groups}
                used={axis.get('group') for n,axis in proposed.items() if n not in names}
                group=next('pair%d' % i for i in range(1,len(used)+2) if 'pair%d' % i not in used)
                for name in names:proposed[name]['group']=group
                problem=_pair_problem(fields,proposed)
                if problem:raise ValueError(problem)
            left=_pair_numbers(proposed)
            for name,axis in proposed.items():
                if name not in left:axis['group']=''
            from emx_search import SearchSpace
            SearchSpace(self.source['fields'],list(proposed.values()))
        except ValueError as exc:
            messagebox.showerror('Cannot pair',str(exc),parent=self);return
        self.axes=proposed;self._edited_axis=copy.deepcopy(proposed.get(ids[0]));self._render_fields();self._estimate();self._refresh_chart_choices()

    def _build_goals(self,goal):
        self.goal_tab=goal;goal.columnconfigure(0,weight=1)
        self.goal_pin_notice=ttk.Label(goal,text=CUSTOM_PIN_NOTICE,style='Warn.TLabel',wraplength=350)
        self.goal_pin_notice.grid(row=0,column=0,sticky='w');self.goal_pin_notice.grid_remove()
        self.goal_help=tk.StringVar(value=GOAL_HELP)
        self.goal_tree=ttk.Treeview(goal,columns=('kind','metric','freq','rule','value'),show='headings',height=4,selectmode='browse')
        # Metric holds pin keys such as Lp[pin_1,pin_2]; it takes the spare width.
        for col,title,width in (('kind','Type',74),('metric','Metric',100),('freq','GHz',44),('rule','Rule',68),('value','Value',58)):
            self.goal_tree.heading(col,text=title,anchor='w');self.goal_tree.column(col,width=width,stretch=True)
        self.goal_tree.tag_configure('pin_error',foreground=PIN_ERROR)
        self.goal_tree.grid(row=2,column=0,sticky='ew');self.goal_tree.bind('<<TreeviewSelect>>',self._goal_selected)
        editor=ttk.Frame(goal);editor.grid(row=3,column=0,sticky='ew',pady=(8,0));editor.columnconfigure(0,weight=1);editor.columnconfigure(1,minsize=180)
        self.goal_vars={k:tk.StringVar(value=v) for k,v in dict(kind='Objective',metric='',frequency='',rule='maximize',low='',high='').items()}
        self.goal_widgets={};self.goal_rows={}
        texts=dict(kind=('Type','Goal: the optimizer improves it.  Limit: a result must meet it to count as good.'),
                   metric=('Metric','L inductance, Q quality factor, Lp / Ls and Qp / Qs of the primary and secondary, k coupling.'),
                   frequency=('At frequency','One of the simulated frequencies (EM settings, Frequency).'),rule=('Rule','What counts as better, or which side of the limit is allowed.'),
                   low=('Value','Inductances in pH; Q and k have no unit.'),high=('Upper value','Upper end of the allowed range.'))
        for row,key in enumerate(('kind','metric','frequency','rule','low','high')):
            label,help=texts[key];name=ttk.Label(editor,text=label);name.grid(row=row,column=0,sticky='w',pady=2)
            if key in ('kind','metric','rule'):
                values={'kind':('Objective','Constraint'),'metric':('L','Q','Lp','Ls','k','Qp','Qs'),'rule':('maximize','minimize','target')}[key]
                widget=ui_kit.ChoiceBox(editor,self.goal_vars[key],values=values,show=lambda v:GOAL_TEXT.get(v,v),width=8)
            elif key=='frequency':widget=ttk.Combobox(editor,textvariable=self.goal_vars[key],values=(),state='normal',width=8)
            else:widget=ttk.Entry(editor,textvariable=self.goal_vars[key],width=8)
            widget.grid(row=row,column=1,sticky='ew',pady=2);self.goal_widgets[key]=widget;self.goal_rows[key]=(name,widget)
            if key=='frequency':ttk.Label(editor,text='GHz',style='Unit.TLabel').grid(row=row,column=2,sticky='w',padx=(6,0))
            if key in ('low','high'):
                unit=ttk.Label(editor,text='',style='Unit.TLabel',width=3);unit.grid(row=row,column=2,sticky='w',padx=(6,0));self.goal_rows[key]=(name,widget,unit)
            ui_kit.Tooltip(name,help);ui_kit.Tooltip(widget,help)
        self.goal_widgets['kind'].bind('<<ComboboxSelected>>',self._goal_kind_changed)
        self.goal_vars['rule'].trace_add('write',lambda *args:self._show_goal_rows())
        # Pin assignment: + / − for L/Q-type metrics, two pairs for k.
        pins=ttk.Frame(editor);pins.grid(row=6,column=0,columnspan=3,sticky='ew',pady=(4,0));self.goal_pin_frame=pins
        pins.columnconfigure(1,weight=1);pins.columnconfigure(3,weight=1)
        self.goal_pin_hint=tk.StringVar(value='')
        ttk.Label(pins,textvariable=self.goal_pin_hint,style='Muted.TLabel',wraplength=350,justify='left').grid(row=0,column=0,columnspan=4,sticky='w')
        self.goal_pin_vars=[tk.StringVar(value='') for _ in range(4)];self.goal_pin_labels=[];self.goal_pin_widgets=[]
        for i in range(4):
            row,col=1+i//2,(i%2)*2
            label=ttk.Label(pins,text='');label.grid(row=row,column=col,sticky='w',padx=(0 if col==0 else 8,4),pady=2)
            box=ttk.Combobox(pins,textvariable=self.goal_pin_vars[i],values=(),state='readonly',width=8);box.grid(row=row,column=col+1,sticky='ew',pady=2)
            self.goal_pin_labels.append(label);self.goal_pin_widgets.append(box)
        self.goal_vars['metric'].trace_add('write',lambda *args:(self._goal_update_pin_widgets(),self._goal_update_units()))
        self._goal_update_pin_widgets();self._goal_update_units()
        controls=ttk.Frame(goal);controls.grid(row=4,column=0,sticky='ew',pady=(8,0))
        self.goal_add_btn=ttk.Button(controls,text='Add',command=lambda:self._goal_apply(False));self.goal_add_btn.pack(side='left')
        self.goal_update_btn=ttk.Button(controls,text='Update selected',command=lambda:self._goal_apply(True));self.goal_update_btn.pack(side='left',padx=8)
        self.goal_remove_btn=ttk.Button(controls,text='Remove',command=self._goal_remove);self.goal_remove_btn.pack(side='left')
        self.goal_status=tk.StringVar(value='')
        ttk.Label(goal,textvariable=self.goal_status,style='Muted.TLabel',wraplength=350,justify='left').grid(row=5,column=0,sticky='w',pady=(6,0))
        self.goal_text_open=tk.BooleanVar(value=False)
        text_toggle=ttk.Checkbutton(goal,text='Edit as text',variable=self.goal_text_open,command=self._toggle_goal_text);text_toggle.grid(row=6,column=0,sticky='w')
        ui_kit.Tooltip(text_toggle,'One goal or limit per line: metric, frequency in Hz, rule, value, scale.  Inductance values in this text are in nH.  Handy for copying between runs.')
        self.goal_text_frame=ttk.Frame(goal);self.goal_text_frame.grid(row=7,column=0,sticky='ew');self.goal_text_frame.columnconfigure(0,weight=1)
        ttk.Label(self.goal_text_frame,text='Goals (one per line; pins as Lp[pin_1,pin_2]; L in nH)',style='Muted.TLabel').grid(row=0,column=0,sticky='w')
        self.objectives=ui_kit.text_box(self.goal_text_frame,height=3,width=20,wrap='none');self.objectives.grid(row=1,column=0,sticky='ew')
        ttk.Label(self.goal_text_frame,text='Limits (between uses low:high)',style='Muted.TLabel').grid(row=2,column=0,sticky='w',pady=(6,0))
        self.constraints=ui_kit.text_box(self.goal_text_frame,height=3,width=20,wrap='none');self.constraints.grid(row=3,column=0,sticky='ew')
        self.goal_text_frame.grid_remove()
        self._show_goal_rows()

    def _show_goal_rows(self):
        rule=self.goal_vars['rule'].get()
        for key,show in (('low',rule not in ('maximize','minimize')),('high',rule=='between')):
            for widget in self.goal_rows.get(key,()):widget.grid() if show else widget.grid_remove()
        if 'low' in self.goal_rows:self.goal_rows['low'][0].configure(text={'target':'Target value','between':'Lower value'}.get(rule,'Limit value'))

    def _goal_update_units(self):
        for key in ('low','high'):
            if key in self.goal_rows:self.goal_rows[key][2].configure(text=_value_unit(self.goal_vars['metric'].get()))

    def _build_optimizer(self,body):
        self.advanced=body;body.columnconfigure(0,weight=1);body.columnconfigure(1,minsize=180)
        name=ttk.Label(body,text='Algorithm');name.grid(row=1,column=0,sticky='w',pady=2)
        ui_kit.ChoiceBox(body,self.opt['algorithm'],textvariable=self.opt['algorithm'],values=('nsga2','de','bayesian'),show=lambda v:ALGORITHM_TEXT.get(v,(v,''))[0],width=8).grid(row=1,column=1,sticky='ew',pady=2)
        self.algorithm_help=tk.StringVar(value='')
        ttk.Label(body,textvariable=self.algorithm_help,style='Muted.TLabel',wraplength=350,justify='left').grid(row=2,column=0,columnspan=2,sticky='w',pady=(0,6))
        def describe(*args):self.algorithm_help.set(ALGORITHM_TEXT.get(self.opt['algorithm'].get(),('',''))[1])
        self.opt['algorithm'].trace_add('write',describe);describe()
        for row,(key,label,help) in enumerate((('population','Candidates per round','Layouts simulated in each round.  More: wider search, more solver time.'),
                                               ('generations','Rounds','How often the optimizer learns from the results and proposes new layouts.'),
                                               ('seed','Random seed','The same seed repeats the same search.')),3):
            name=ttk.Label(body,text=label);name.grid(row=row,column=0,sticky='w',pady=2)
            entry=ttk.Entry(body,textvariable=self.opt[key],width=8);entry.grid(row=row,column=1,sticky='ew',pady=2)
            ui_kit.Tooltip(name,help);ui_kit.Tooltip(entry,help)

    def _mode_changed(self):
        """Every run type shows only its own settings, with what they are for."""
        mode=self.mode.get()
        self.mode_help.set(MODE_TEXT.get(mode,''))
        for section in self.section_widgets.values():section['card'].pack_forget()
        layout=dict(single=('goals',),sweep=('ranges','goals'),optimize=('goals','ranges','optimizer')).get(mode,())
        for key in layout:
            section=self.section_widgets[key];title,note=SECTION_TEXT[mode][key]
            section['card'].title.configure(text=title);section['note'].set(note);section['card'].pack(fill='x',pady=(0,12),before=self.history_panel)
        if 'goals' in layout:self.section_widgets['goals']['card'].set(mode=='optimize' or self._custom_pins() or bool(self._goal_lines(self.objectives) or self._goal_lines(self.constraints)))
        self.sidebar.canvas.yview_moveto(0)
        self._refresh_chart_choices();self._update_start_label();self._update_empty_text()

    def _planned_runs(self):
        """Runs a start would make (None: unknown, for example an invalid range)."""
        if self.mode.get()=='single':return 1
        size=self._combinations
        if size is None:return None
        if self.mode.get()=='sweep':return size
        try:return min(size,int(self.opt['population'].get())*int(self.opt['generations'].get())) if self.axes else 0
        except ValueError:return None

    def _update_start_label(self):
        if not hasattr(self,'start_btn'):return
        mode=self.mode.get();runs=self._planned_runs()
        count='' if runs is None else '  ·  %s run%s' % (runs,'' if runs==1 else 's')
        self.start_btn.configure(text={'single':'Run EM','sweep':'Start sweep'+count,'optimize':'Start optimization'}.get(mode,'Start'))
        if self._combinations is None:return
        if not self.axes:self.estimate.set('Nothing varies yet: a sweep would simulate the layout once.' if mode=='sweep' else 'Give at least one parameter a range.')
        elif mode=='sweep':self.estimate.set('%s combination%s in total.' % (self._combinations,'' if self._combinations==1 else 's'))
        else:self.estimate.set('%s possible layouts; the optimizer simulates %s of them.' % (self._combinations,'up to %s' % runs if runs is not None else 'some'))

    # --- EM settings window --------------------------------------------------------------------------------------------
    def _build_settings_window(self):
        top,body=ui_kit.window(self,'EM settings','Used by every single run, sweep and optimization')
        top.protocol('WM_DELETE_WINDOW',self.close_settings);self.settings_window=top
        head=self.solver_row=ttk.Frame(body)               # shown by _offer_choices when there is a choice
        ttk.Label(head,text='Solver').pack(side='left',padx=(0,12))
        choices=[('emx','EMX')]+[(name,item.title) for name,item in em_solver.profiles().items()]
        switch=ui_kit.Segmented(head,self.solver_var,choices,command=lambda:self._set_solver(self.solver_var.get()))
        switch.pack(side='left');self.solver_buttons=switch.buttons
        for name,item in em_solver.profiles().items():
            if item.label_var:self.solver_buttons[name].configure(textvariable=self.v[item.label_var])
        ttk.Label(head,text='Each solver keeps its own values.',style='Muted.TLabel').pack(side='left',padx=12)
        book=ttk.Notebook(body);book.pack(fill='both',expand=True);self.settings_tabs=book;self.tab_frames={}
        for key,title in (('frequency','Frequency'),('accuracy','Accuracy'),('files','Files'),('run','Jobs'),('advanced','Advanced')):
            page=ttk.Frame(book,padding=(16,14));page.columnconfigure(0,minsize=190);page.columnconfigure(1,weight=1,minsize=300);page.columnconfigure(2,minsize=36);book.add(page,text=title);self.tab_frames[key]=page
        self._settings_frequency(self.tab_frames['frequency']);self._settings_accuracy(self.tab_frames['accuracy']);self._settings_files(self.tab_frames['files'])
        self._settings_run(self.tab_frames['run']);self._settings_advanced(self.tab_frames['advanced'])
        foot=ttk.Frame(body);foot.pack(fill='x',pady=(12,0))
        ttk.Label(foot,text='Changes apply to the next run.',style='Muted.TLabel').pack(side='left')
        ttk.Button(foot,text='Done',style='Primary.TButton',command=self.close_settings).pack(side='right')
        watched=['parallel','freq_start','freq_stop','freq_amount','freq_mode','freq_values','extra','edge','thickness','via']+list(PROFILE_KEYS)
        for name,item in em_solver.profiles().items():
            watched+=[name+'_executable']+[key for key in item.page_values() if key not in PROFILE_KEYS]
        for submission in em_solver.submissions().values():
            watched+=[submission.prefix+'_'+field[0] for field in submission.fields]
        watched=[key for key in dict.fromkeys(watched) if key in self.v]
        for key in watched:self.v[key].trace_add('write',lambda *args:self._update_run_preview())
        for variable in (self.run_mode,self.equal_current):variable.trace_add('write',lambda *args:self._update_run_preview())
        self.v['freq_mode'].trace_add('write',lambda *args:self._show_frequency_rows())

    def _settings_line(self,parent,row,label,widget,unit='',help='',span=1):
        name=ttk.Label(parent,text=label);name.grid(row=row,column=0,sticky='w',pady=4,padx=(0,12))
        widget.grid(row=row,column=1,columnspan=span,sticky='ew',pady=4)
        cells=[name,widget]
        if unit:
            mark=ttk.Label(parent,text=unit,style='Unit.TLabel');mark.grid(row=row,column=2,sticky='w',padx=(6,0));cells.append(mark)
        if help:
            for cell in (name,widget):ui_kit.Tooltip(cell,help)
        return cells

    def _settings_note(self,parent,row,**options):
        label=ttk.Label(parent,style='Muted.TLabel',wraplength=520,justify='left',**options);label.grid(row=row,column=0,columnspan=4,sticky='w',pady=(2,6));return label

    def _short_note(self,parent,row,variable):
        """The first sentence of a long message; all of it on hover."""
        shown=tk.StringVar(value='');label=self._settings_note(parent,row,textvariable=shown)
        def refresh(*args):
            text=variable.get();first=re.split(r'(?<=[a-z\d)])\. |; ',text,maxsplit=1)[0]
            shown.set(text if len(text)<=130 else (first if len(first)<=130 else first[:128])+' …')
        variable.trace_add('write',refresh);refresh();ui_kit.Tooltip(label,lambda:variable.get() if variable.get()!=shown.get() else '')

    def _settings_frequency(self,page):
        self.ghz={key:ui_kit.ScaledVar(self,self.v[key]) for key in ('freq_start','freq_stop','freq_values','freq_amount')}
        self.freq_labels={};self.freq_cells={}
        self.freq_mode_box=ui_kit.ChoiceBox(page,self.v['freq_mode'],values=('linear','log','step','list','single'),show=lambda v:FREQUENCY_TEXT.get(v,v))
        self.freq_cells['freq_mode']=self._settings_line(page,0,'Frequencies',self.freq_mode_box,help='How the simulated frequencies are chosen.  Goals and charts use these frequencies.')
        for row,(key,label,help) in enumerate((('freq_start','From','First frequency.'),('freq_stop','To','Last frequency.'),('freq_amount','Number of points','')),1):
            entry=ttk.Entry(page,textvariable=self.v[key]);cells=self._settings_line(page,row,label,entry,'GHz',help)
            self.freq_cells[key]=cells;self.freq_labels[key]=cells[0]
        self.list_row=ttk.Frame(page);self.list_row.grid(row=4,column=0,columnspan=3,sticky='ew');self.list_row.columnconfigure(0,minsize=190);self.list_row.columnconfigure(2,minsize=36);self.list_row.columnconfigure(1,weight=1)
        self.list_label=ttk.Label(self.list_row,text='Frequency list');self.list_label.grid(row=0,column=0,sticky='w',pady=4)
        ttk.Entry(self.list_row,textvariable=self.ghz['freq_values'].variable).grid(row=0,column=1,sticky='ew',pady=4)
        ttk.Label(self.list_row,text='GHz',style='Unit.TLabel').grid(row=0,column=2,padx=(6,0))
        self.discrete_row=ttk.Frame(page);self.discrete_row.grid(row=5,column=0,columnspan=3,sticky='ew');self.discrete_row.columnconfigure(0,minsize=190);self.discrete_row.columnconfigure(2,minsize=36);self.discrete_row.columnconfigure(1,weight=1)
        name=ttk.Label(self.discrete_row,text='Always solve at');name.grid(row=0,column=0,sticky='w',pady=4)
        entry=ttk.Entry(self.discrete_row,textvariable=self.v['discrete']);entry.grid(row=0,column=1,sticky='ew',pady=4)
        for widget in (name,entry):ui_kit.Tooltip(widget,lambda:self._profile().discrete_help if self._profile() else '')
        self.freq_summary=tk.StringVar(value='');self._settings_note(page,6,textvariable=self.freq_summary)

    def _show_frequency_rows(self):
        """Only the inputs of the chosen frequency mode, in GHz for every solver."""
        if not hasattr(self,'freq_cells'):return
        ew=self._active_solver!='emx';mode=self.v['freq_mode'].get()
        used=('freq_start','freq_stop','freq_amount') if ew or mode in ('linear','log','count','step') else ('freq_start',) if mode=='single' else ()
        for key in ('freq_start','freq_stop','freq_amount'):
            for cell in self.freq_cells[key]:cell.grid() if key in used else cell.grid_remove()
            stepped=ew or mode=='step'
            scaled=not ew and (key!='freq_amount' or mode=='step')
            self.freq_cells[key][1].configure(textvariable=self.ghz[key].variable if scaled else self.v[key])
            if key=='freq_amount':
                self.freq_labels[key].configure(text='Step' if stepped else 'Number of points');self.freq_cells[key][2].configure(text='GHz' if stepped else '')
        self.freq_labels['freq_start'].configure(text='Frequency' if not ew and mode=='single' else 'From')
        self.list_row.grid() if not ew and mode=='list' else self.list_row.grid_remove()

    def _settings_accuracy(self,page):
        self.accuracy_labels={}
        for row,(key,label,help) in enumerate((('edge','Edge mesh width','Mesh cell size along the metal edges.  Smaller: more accurate and slower.'),
                                               ('thickness','Thickness mesh','Mesh cell size through the metal thickness.  Smaller: better loss (Q) at high frequency, slower.'),
                                               ('via','Merge vias closer than','Vias closer together than this are simulated as one block.'))):
            option=self.accuracy_labels[key]=tk.StringVar(value='')
            self._settings_line(page,row,label,ttk.Entry(page,textvariable=self.v[key]),'µm',lambda text=help,option=option:'%s\n\nSolver option: %s' % (text,option.get()))
        self.equal_check=ttk.Checkbutton(page,text='Force equal current in split conductors',variable=self.equal_current);self.equal_check.grid(row=3,column=0,columnspan=3,sticky='w',pady=(8,0))
        self.equal_note=tk.StringVar(value='');ui_kit.Tooltip(self.equal_check,self.equal_note.get)
        self.conditions=ttk.Frame(page);self.conditions.grid(row=4,column=0,columnspan=3,sticky='ew',pady=(12,0));self.conditions.columnconfigure(0,minsize=190);self.conditions.columnconfigure(2,minsize=36);self.conditions.columnconfigure(1,weight=1)
        for row,(label,key,unit) in enumerate((('Temperature','temperature','°C'),('Corner','corner',''))):
            ttk.Label(self.conditions,text=label).grid(row=row,column=0,sticky='w',pady=4)
            ttk.Entry(self.conditions,textvariable=self.v[key]).grid(row=row,column=1,sticky='ew',pady=4);ttk.Label(self.conditions,text=unit,style='Unit.TLabel').grid(row=row,column=2,padx=(6,0))
        ttk.Label(self.conditions,text='Several values, separated by commas, give one result each; the first one is shown.',style='Muted.TLabel',wraplength=520).grid(row=2,column=0,columnspan=3,sticky='w')

    def _file_line(self,page,row,label,variable,browse,help):
        name=ttk.Label(page,text=label);name.grid(row=row,column=0,sticky='w',pady=4,padx=(0,12))
        entry=ttk.Entry(page,textvariable=variable);entry.grid(row=row,column=1,sticky='ew',pady=4)
        button=ttk.Button(page,text='Browse…',command=browse);button.grid(row=row,column=2,padx=(8,0),pady=4)
        for widget in (name,entry):ui_kit.Tooltip(widget,help)
        return name,entry,button

    def _settings_files(self,page):
        self.path_labels=[];self.path_entries=[];self.path_buttons=[]
        ttk.Label(page,text='Found automatically from the library’s technology and this machine.  Type or browse only to use something else; clear a field to go back to automatic.',style='Note.TLabel',wraplength=560,justify='left').grid(row=0,column=0,columnspan=3,sticky='w',pady=(0,8))
        self.path_origins=[]
        for row,help in ((0,'The solver program.'),(1,'Describes the metal and dielectric stack of the technology for the solver.  EMX: clear the field to have it found automatically again.')):
            name,entry,button=self._file_line(page,row+1,'',self.v['emx_executable'],lambda r=row:self._browse_path(self._path_keys()[r]),help)
            entry.bind('<Return>',self._paths_edited);entry.bind('<FocusOut>',self._paths_edited)
            origin=tk.StringVar(value='');ttk.Label(page,textvariable=origin,style='Muted.TLabel',width=11).grid(row=row+1,column=3,sticky='w',padx=(8,0));self.path_origins.append(origin)
            self.path_labels.append(name);self.path_entries.append(entry);self.path_buttons.append(button)
        _,self.layer_map_entry,self.layer_map_button=self._file_line(page,3,'Layer map (GDS)',self.v['layer_map'],self._browse_layer_map,'Maps the layout layers to GDS numbers for the export to the solver.  Blank: found automatically.')
        self.layer_map_entry.bind('<Return>',lambda e:self._refresh_layer_status());self.layer_map_entry.bind('<FocusOut>',lambda e:self._refresh_layer_status())
        _,self.output_entry,_=self._file_line(page,4,'Results folder',self.v['output'],self.choose_output,'Every run gets its own folder below this one.')
        self.discovery_text=tk.StringVar(value='Draw a layout to look for the files.');self._short_note(page,5,self.discovery_text)
        self.discovery_text.trace_add('write',lambda *args:self._update_settings_summary())
        for variable in (self.discovery_text,self.v['emx_executable'],self.v['process_file']):variable.trace_add('write',self._show_path_origins)
        self.layer_map_text=tk.StringVar(value='');self._short_note(page,6,self.layer_map_text)
        self.detect_btn=ttk.Button(page,text='Find again',command=self._reset_auto_paths);self.detect_btn.grid(row=7,column=0,sticky='w')
        ui_kit.Tooltip(self.detect_btn,'Clear the solver and process file and look for them again.')

    def _settings_run(self,page):
        where=ttk.Frame(page)
        ttk.Radiobutton(where,text='On this machine',value='local',variable=self.run_mode).pack(side='left')
        submissions=em_solver.submissions();self.run_mode_buttons={}
        for mode,submission in submissions.items():
            text='Own command' if mode=='server' and len(submissions)>1 else submission.radio_text
            button=ttk.Radiobutton(where,text=text,value=mode,variable=self.run_mode);button.pack(side='left',padx=(16,0));self.run_mode_buttons[mode]=button
        self._settings_line(page,0,'Run the solver',where)
        self.run_mode.trace_add('write',lambda *_args:self._offer_choices() if self.settings_window.winfo_exists() else None)
        self.submission_widgets={};used=1
        for mode,submission in submissions.items():          # one is shown at a time, so they share the rows
            widgets=self.submission_widgets[mode]=[];row=1
            for field,label,unit,help in submission.fields:
                key=submission.prefix+'_'+field
                widgets+=self._settings_line(page,row,label,ttk.Entry(page,textvariable=self.v[key]),unit,help);row+=1
                if field=='command':
                    widgets.append(self._settings_note(page,row,text='Must wait for the job.  {script} is required; the resulting command is shown in the last tab.'));row+=1
            used=max(used,row)
        cells=self._settings_line(page,used,'Threads per simulation',ttk.Entry(page,textvariable=self.v['parallel']),'','CPU threads of one solver process (--parallel).');self.threads_label=cells[0]
        self._settings_line(page,used+1,'Simulations at once',ttk.Entry(page,textvariable=self.v['concurrency']),'','How many layouts are simulated at the same time.')
        self.memory_entry=ttk.Entry(page,textvariable=self.v['memory']);self.memory_cells=self._settings_line(page,used+2,'Memory limit',self.memory_entry,'MB','Memory one EMX process may use.');self.memory_label=self.memory_cells[0]
        self._settings_line(page,used+3,'Stop a simulation after',ttk.Entry(page,textvariable=self.v['timeout']),'s','A simulation that takes longer counts as failed.')
        check=ttk.Checkbutton(page,text='Delete temporary files of successful simulations',variable=self.cleanup);check.grid(row=used+4,column=0,columnspan=3,sticky='w',pady=(6,0))
        self.run_hint=tk.StringVar(value='')
        ttk.Label(page,textvariable=self.run_hint,style='Warn.TLabel',wraplength=520,justify='left').grid(row=used+5,column=0,columnspan=4,sticky='w',pady=(6,0))

    def _offer_choices(self):
        """Show the solvers and ways to run that this site has; the generic ones only when they are configured or in use."""
        solvers=em_solver.offered_solvers(self._active_solver)
        for name,button in self.solver_buttons.items():
            if name in solvers:button.grid()
            else:button.grid_remove()
        if len(solvers)<2:self.solver_row.pack_forget()
        elif not self.solver_row.winfo_manager():self.solver_row.pack(fill='x',pady=(0,12),before=self.settings_tabs)
        modes=em_solver.offered_run_modes(self.run_mode.get())
        for mode,button in self.run_mode_buttons.items():
            if mode not in modes:button.pack_forget()
            elif not button.winfo_manager():button.pack(side='left',padx=(16,0))

    def _command_box(self,page,item):
        """The editable command of one profile: one line and its help per field, the item formats folded away."""
        box=ttk.Frame(page);box.columnconfigure(0,minsize=190);box.columnconfigure(1,weight=1);box.columnconfigure(2,minsize=36)
        for index,(key,label,_,help) in enumerate(item.command_fields):
            self._settings_line(box,index,label,ttk.Entry(box,textvariable=self.v[key]),help=help)
        if item.command_fields:
            self._settings_note(box,len(item.command_fields),text='Hover a field for its placeholders; the result is previewed below.')
        if item.item_fields:
            folded=ui_kit.Collapsible(box,'Item formats',opened=False,on_toggle=lambda opened:self._item_formats_toggled(opened))
            folded.grid(row=len(item.command_fields)+1,column=0,columnspan=3,sticky='ew')
            inner=ttk.Frame(folded.body);inner.grid(row=0,column=0,sticky='ew')
            for index,(key,label,_,help) in enumerate(item.item_fields):          # two a row: the window stays low
                row,column=divmod(index,2);inner.columnconfigure(2*column+1,weight=1)
                name=ttk.Label(inner,text=label);name.grid(row=row,column=2*column,sticky='w',pady=4,padx=(12*column,8))
                entry=ttk.Entry(inner,textvariable=self.v[key],width=18);entry.grid(row=row,column=2*column+1,sticky='ew',pady=4)
                for widget in (name,entry):ui_kit.Tooltip(widget,help)
        return box

    def _item_formats_toggled(self,opened):
        """Keep the window inside the screen: the preview gives its room to the open item formats."""
        self._formats_open=opened
        if hasattr(self,'preview_box'):self._update_run_preview()

    def _fit_settings(self):
        """Grow the open settings window when a solver or run mode needs more room, keeping it on the screen."""
        top=self.settings_window
        if top.state()=='withdrawn':return
        top.update_idletasks()
        width=min(max(top.winfo_width(),top.winfo_reqwidth()),top.winfo_screenwidth()-40)
        height=min(max(top.winfo_height(),top.winfo_reqheight()),top.winfo_screenheight()-40)
        if (width,height)==(top.winfo_width(),top.winfo_height()):return
        x=max(0,min(top.winfo_x(),top.winfo_screenwidth()-width))
        y=max(0,min(top.winfo_y(),top.winfo_screenheight()-height-40))
        top.geometry('%dx%d+%d+%d'%(width,height,x,y))

    def _settings_advanced(self,page):
        self.options_label=self._settings_line(page,1,'Extra solver options',ttk.Entry(page,textvariable=self.v['extra']),help='Added to the solver command as typed.')[0]
        self.key_row=ttk.Frame(page);self.key_row.grid(row=2,column=0,columnspan=2,sticky='ew');self.key_row.columnconfigure(0,minsize=190);self.key_row.columnconfigure(1,weight=1)
        self.key_label=ttk.Label(self.key_row,text='Key');self.key_label.grid(row=0,column=0,sticky='w',pady=4);ttk.Entry(self.key_row,textvariable=self.v['key']).grid(row=0,column=1,sticky='ew',pady=4)
        ttk.Label(page,textvariable=self.pin_text,style='Muted.TLabel',wraplength=520,justify='left').grid(row=4,column=0,columnspan=3,sticky='w',pady=(4,8))
        self.command_boxes={};self._formats_open=False
        for name,item in em_solver.profiles().items():
            if item.command_fields:
                box=self.command_boxes[name]=self._command_box(page,item);box.grid(row=0,column=0,columnspan=3,sticky='ew')
        self.external_box=self.command_boxes.get('external')
        self.run_preview=tk.StringVar(value='')
        self.preview_label=ttk.Label(page,text='Command');self.preview_label.grid(row=5,column=0,sticky='nw',pady=4)
        self.preview_box=ui_kit.text_box(page,height=7,width=52,wrap='char');self.preview_box.grid(row=5,column=1,sticky='ew',pady=4)
        def show(*args):
            self.preview_box.configure(state='normal');self.preview_box.delete('1.0','end');self.preview_box.insert('1.0',self.run_preview.get());self.preview_box.configure(state='disabled')
            item=self._profile()
            self.preview_box.configure(height=4 if item and item.command_fields else 7)
            shown=self.run_preview.get() and not (self._formats_open and item and item.item_fields)
            for widget in (self.preview_label,self.preview_box):widget.grid() if shown else widget.grid_remove()
        self._show_preview=show
        self.run_preview.trace_add('write',show);show()

    def open_settings(self,tab=None):
        """Show the EM settings window (it stays open beside the page)."""
        if tab:self.settings_tabs.select(self.tab_frames[tab])
        if self.settings_window.state()=='withdrawn':
            owner=self.winfo_toplevel()
            if owner.winfo_viewable():self.settings_window.transient(owner)
            if getattr(self,'_settings_shown',False):self.settings_window.deiconify()
            else:ui_kit.show(self.settings_window,self);self._settings_shown=True
        self.after_idle(self._show_path_ends);self.after_idle(self._fit_settings)
        self.settings_window.lift();self.settings_window.focus_set()

    def _show_path_ends(self):
        """The end of a long path matters most."""
        for entry in self.path_entries+[self.layer_map_entry,self.output_entry]:entry.xview_moveto(1)

    def close_settings(self):
        self.settings_window.withdraw()

    def _update_settings_summary(self):
        """The one line that says what the next run uses, or what still needs a decision."""
        if not hasattr(self,'settings_summary') or not hasattr(self,'freq_summary'):return
        get=lambda k:self.v[k].get().strip();problem=self._files_problem
        try:
            values=[f/1e9 for f in solver_frequencies(get,self._active_solver)]
            span='%.4g GHz' % values[0] if len(values)==1 else '%.4g–%.4g GHz, %s points' % (min(values),max(values),len(values))
            shown=', '.join('%.4g' % v for v in values[:8])+(' … %.4g' % values[-1] if len(values)>8 else '')
            self.freq_summary.set('%s frequenc%s: %s GHz' % (len(values),'y' if len(values)==1 else 'ies',shown))
        except (ValueError,TypeError) as exc:
            span='';self.freq_summary.set(str(exc));problem=problem or 'Frequencies: '+str(exc)
        item=self._profile()
        if item:problem=problem or item.page_problem(get)
        solver=item.label({'label':get(item.label_var)} if item.label_var else None) if item else 'EMX'
        if problem:self.settings_summary.set(problem if len(problem)<=90 else problem[:88]+'…')
        else:self.settings_summary.set(('Next run: ' if getattr(self.campaign,'loaded',False) else '')+'  ·  '.join((solver,span,'mesh %s µm' % get('edge'),'server' if self.run_mode.get()!='local' else 'this machine')))
        self.summary_label.configure(style='Warn.TLabel' if problem else 'Muted.TLabel')
        self.settings_problem=problem

    # --- results ---------------------------------------------------------------------------------------------------------
    def _build_chart_editor(self,parent):
        """What the chart shows; opened and closed by New chart / Edit, only the inputs the chart uses, in one row."""
        self.chart_editor=ttk.Frame(parent,style='Raised.TFrame',padding=(10,6));self.chart_editor.grid(row=1,column=0,sticky='ew',pady=(0,6));self.chart_editor.grid_remove()
        self.chart_vars={key:tk.StringVar(value='') for key in ('x','y','x_frequency_hz','y_frequency_hz','grid_y','slice','slice_value','z','z_frequency_hz')}
        self._x_by_default=False       # True while the horizontal axis was filled in here, not chosen
        self.chart_vars['x'].trace_add('write',lambda *_:setattr(self,'_x_by_default',False))
        self.placement=tk.StringVar(value='same')
        self.chart_combos={};self.chart_cells={}
        fields=(('Horizontal','x'),('at','x_frequency_hz'),('Vertical','y'),('at','y_frequency_hz'),('Second parameter','grid_y'),('Keep','slice'),('fixed at','slice_value'),('Colour','z'),('at','z_frequency_hz'),('Add to','placement'))
        self.chart_line=ttk.Frame(self.chart_editor,style='Raised.TFrame')
        self.chart_apply=ttk.Button(self.chart_editor,text='Add chart',style='Primary.TButton',command=self._apply_chart_editor);self.chart_apply.pack(side='right',anchor='s',padx=(8,0))   # packed first: keeps its room
        self.chart_line.pack(side='left',fill='x',expand=True)
        for column,(label,key) in enumerate(fields):
            short=key.endswith('_hz') or key in ('slice_value','placement')
            name=ttk.Label(self.chart_line,text=label,style='Raised.TLabel',width=1)
            if key=='placement':
                box=ui_kit.ChoiceBox(self.chart_line,self.placement,values=('same','new'),show=lambda v:PLACEMENT_TEXT.get(v,v),width=1)
                ui_kit.Tooltip(box,'Same page: a tile beside the charts in front (at most three in a row).  New page: a page of its own.')
            else:
                box=ui_kit.ChoiceBox(self.chart_line,self.chart_vars[key],show=_ghz_text if key.endswith('_hz') else self._field_text,width=1)
                self.chart_combos[key]=box;box.bind('<<ComboboxSelected>>',lambda e:self._refresh_chart_choices())
            name.grid(row=0,column=column,sticky='ew',padx=(0,6));box.grid(row=1,column=column,sticky='ew',padx=(0,6))
            self.chart_cells[key]=(name,box)
        self._size_chart_cells()

    def _size_chart_cells(self):
        """The shown inputs share the row: names get more room than numbers, none wraps to a second line."""
        for column,(key,cells) in enumerate(self.chart_cells.items()):
            shown=bool(cells[1].winfo_manager())
            weight=2 if key.endswith('_hz') or key in ('slice_value','placement') else 3
            self.chart_line.columnconfigure(column,weight=weight if shown else 0,uniform='cell' if shown else '',minsize=0)

    def _show_chart_cell(self,key,shown):
        for cell in self.chart_cells.get(key,()):cell.grid() if shown else cell.grid_remove()

    def _field_text(self,name):
        """Label of a parameter (charts and tables store the parameter names)."""
        if name==FREQUENCY:return 'Frequency'
        fields=(getattr(self,'source',None) or {}).get('fields') or []
        return next((str(field.get('label') or name) for field in fields if field.get('name')==name),str(name).replace('_',' '))

    def _open_chart_editor(self,action):
        self._chart_action=action
        self.manager_open.set(action is not None);self._toggle_manager()
        if action:
            self.chart_apply.configure(text='Add chart' if action=='add' else 'Update chart')
            self._show_chart_cell('placement',action=='add');self._size_chart_cells()
        self.new_button.configure(style='Open.TButton' if action=='add' else 'Bar.TButton')
        self.edit_button.configure(style='Open.TButton' if action=='update' else 'Bar.TButton')

    def _apply_chart_editor(self):
        before=len(self.charts)
        if self._chart_action=='update' and self._current_chart():self.update_chart()
        else:
            self.add_chart()
            if len(self.charts)>before:self._open_chart_editor(None)

    def new_chart(self):
        """Open the settings of a new chart; pressed again, close them."""
        if self._chart_action=='add':self._open_chart_editor(None);return
        self._refresh_chart_choices();self._open_chart_editor('add')

    def edit_chart(self):
        """Open the settings of the chart in use; pressed again, close them."""
        if self._chart_action=='update':self._open_chart_editor(None);return
        if not self._current_chart():self.new_chart();return
        self._chart_selected();self._open_chart_editor('update')

    def _update_empty_text(self):
        if self.chart_notebook.tabs():self.empty_label.grid_remove();return
        self.empty_text.set('Results are ready: choose New chart to plot them.' if self.rows else {'single':'Run EM simulates the layout as drawn.','sweep':'Give parameters a range on the left, then start the sweep.','optimize':'Set ranges and at least one goal on the left, then start the optimization.'}.get(self.mode.get(),''))
        self.empty_label.grid();self.empty_label.lift()

    def _first_chart(self):
        """After a start without charts: show something as soon as the first results are read."""
        if not self._auto_chart or self.charts:self._auto_chart=False;return
        ready=[ident for ident,row in self.rows.items() if row.get('metrics')]
        if not ready:return
        self._auto_chart=False;config=getattr(self.campaign,'config',{}) or {}
        try:
            if config.get('mode')=='optimize' and config.get('objectives'):
                for var in self.chart_vars.values():var.set('')  # goal against goal, not what another run left
            self._refresh_chart_choices()
            from emx_charts import axis_options,build_chart
            source,config=self._chart_context();rows=list(self.rows.values())
            if config.get('axes'):specs=[self._editor_spec()]
            else:
                # one layout: inductance and Q over frequency
                self.select_row(ready[0]);options=axis_options(source,config,rows)
                measured=[m for m in options['metrics'] if any(m in s for s in self.rows[ready[0]]['metrics'])]
                chosen=[next((m for m in measured if m.split('[')[0] in names),None) for names in (('L','Lp'),('Q','Qp'))]
                specs=[dict(mode=config.get('mode','sweep'),x=FREQUENCY,y=m) for m in chosen if m]
            for spec in specs:
                build_chart(spec,source,config,rows,self.pareto_ids);self._new_chart(spec)
            if specs:self._schedule_plot()
        except (ValueError,KeyError,TypeError):pass

    def _build_footer(self):
        self.status=tk.StringVar(value='Ready')
        foot=ttk.Frame(self,padding=(16,10,16,12));foot.grid(row=2,column=0,columnspan=2,sticky='ew');foot.columnconfigure(0,weight=1)
        self.status_chip=fw.StatusChip(foot,bg=fw.PANEL);self.status_chip.grid(row=0,column=0,sticky='w')
        ui_kit.Tooltip(self.status_chip,self.status.get)
        self.progress=ttk.Progressbar(foot,mode='determinate',length=200);self.progress.grid(row=0,column=1,padx=(12,12))
        busy=lambda:bool(self.is_running or self._result_worker or self._loading)
        chip=ui_kit.bind_status(self.status,self.status_chip,busy)
        def refresh():
            chip();self.progress.grid() if busy() else self.progress.grid_remove()
        self.refresh_status=refresh;self.status.trace_add('write',lambda *args:refresh());refresh()
        ttk.Button(foot,text='Run log',style='Bar.TButton',command=self.show_log).grid(row=0,column=2)
        self.log_lines=[]

    def _solver(self):
        return self._active_solver

    def _profile(self):
        """The profile of the chosen solver; None for EMX."""
        solver=getattr(self,'_active_solver','emx')
        return None if solver=='emx' else em_solver.profile(solver)

    def _capture(self):
        keys=SHARED_KEYS+(PROFILE_KEYS if self._active_solver!='emx' else ())
        values={k:self.v[k].get() for k in keys if k in self.v}
        values['equal_current']=self.equal_current.get()
        return values

    def _set_solver(self,new):
        if new==self._active_solver:return
        self._store[self._active_solver]=self._capture()
        self._active_solver=new
        self._install(new)
        self._goal_refresh_frequencies();self._refresh_chart_choices()

    def _install(self,solver):
        """Load the stored settings of ``solver`` into the shared fields and show / relabel what differs."""
        stored=self._store.get(solver)
        self._active_solver=solver
        if stored:
            for key in SHARED_KEYS+PROFILE_KEYS:
                if key in stored and key in self.v:self.v[key].set(stored[key])
            self.equal_current.set(bool(stored.get('equal_current',False)))
        if self.solver_var.get()!=solver:self.solver_var.set(solver)
        item=self._profile();other=item is not None
        self.path_labels[0].configure(text=item.program_label if other else 'EMX program')
        self.path_labels[1].configure(text=item.tech_label if other else 'Process file')
        for entry,key in zip(self.path_entries,self._path_keys()):entry.configure(textvariable=self.v[key])
        self.detect_btn.grid_remove() if other else self.detect_btn.grid()
        self.discovery_text.set(item.discovery_text if other else 'Draw a layout to look for the files.')
        self._show_path_origins()
        for key,option in zip(('edge','thickness','via'),item.accuracy_options if other else ('-e','-t','-v')):self.accuracy_labels[key].set(option)
        self.memory_entry.configure(state='disabled' if other else 'normal')
        for cell in self.memory_cells:cell.grid_remove() if other else cell.grid()
        self.equal_note.set(item.equal_note if other else 'EMX --uniform-sources.  Off: used automatically where a layout has internal ports.')
        self.options_label.configure(text=item.extra_label if other else 'Extra solver options')
        if other:self.key_label.configure(text=item.key_label)
        for widget,show in ((self.conditions,other),(self.key_row,other),(self.discrete_row,other and item.discrete_help)):
            widget.grid() if show else widget.grid_remove()
        for name,box in self.command_boxes.items():box.grid() if name==solver else box.grid_remove()
        self.settings_tabs.tab(self.tab_frames['advanced'],text='Command' if other and item.command_fields else 'Advanced')
        self._offer_choices()
        self.freq_mode_box.configure(values=item.sweep_modes if other else ('linear','log','step','list','single'))
        self._show_frequency_rows()
        self._files_problem=''
        self._update_run_preview()
        if getattr(self,'source',None):self._refresh_layer_status()

    def _run_fields(self,get):
        """config['run'] of a server run, from the fields of the chosen submission."""
        mode=self.run_mode.get();submission=em_solver.submissions().get(mode)
        return dict({field[0]:get(submission.prefix+'_'+field[0]) for field in submission.fields} if submission else {},mode=mode)

    def _profile_settings(self,item,get):
        return dict(solver=item.name,edge_um=get('edge'),thickness_um=get('thickness'),via_merge_um=get('via'),parallel=get('parallel'),equal_current=self.equal_current.get(),
                    temperature_c=get('temperature'),**{item.name:item.page_settings(get,True)})

    def _update_run_preview(self):
        """Equivalent command lines for copying; warnings about the job request; the summary beside the button."""
        if not hasattr(self,'run_preview'):return
        get=lambda k:self.v[k].get().strip()
        mode=self.run_mode.get()
        hint=[];lines=[];run=None
        for name,widgets in self.submission_widgets.items():
            for widget in widgets:widget.grid() if name==mode else widget.grid_remove()
        try:
            run=em_solver.resolve_run(dict(run=self._run_fields(get)))
            if mode!='local':
                lines.append(em_solver.submit_line(run,log='logs/solver.log'))
        except ValueError as exc:
            hint.append(str(exc))
        item=self._profile()
        cpu=run.get('cpu') if run and mode!='local' else None
        try:
            parallel=None
            if item:
                settings=item.resolve(self._profile_settings(item,get));parallel=settings['parallel']
                pins=self._source_pins() or ['<pin>']
                ports=[('P%03d'%i,name) for i,name in enumerate(pins)]
                lines.append(item.command(settings,item.preview_program(get),'layout.gds','<cell>','<cell>',ports,[n for n,_ in ports],'<job>')[0])
            elif cpu:
                try:parallel=int(get('parallel'))
                except ValueError:pass
            if cpu and isinstance(parallel,int) and parallel>cpu:
                hint.append('%d threads per simulation is larger than the %s cpu request %d.'%(parallel,em_solver.submissions()[mode].cpu_name,cpu))
        except ValueError as exc:
            hint.append(str(exc))
        self.run_preview.set('\n\n'.join(lines));self.run_hint.set(' '.join(hint))
        self._show_preview()
        self._update_settings_summary()
        if hasattr(self,'settings_window'):self.after_idle(self._fit_settings)

    def _toggle_goal_text(self):
        if self.goal_text_open.get():self.goal_text_frame.grid()
        else:self._goal_sync_tree();self.goal_text_frame.grid_remove()

    def _goal_text_changed(self,event=None):
        self._goal_sync_tree();self._refresh_chart_choices();self._refresh_results()

    def _goal_refresh_frequencies(self):
        try:
            get=lambda k:self.v[k].get()
            freqs=solver_frequencies(get,self._active_solver)
            values=tuple(format(f/1e9,'.17g') for f in freqs)
        except (ValueError,TypeError):values=()
        self.goal_widgets['frequency'].configure(values=values)
        if values and self.goal_vars['frequency'].get() not in values and not self.goal_tree.selection():self.goal_vars['frequency'].set(values[0])

    def _goal_kind_changed(self,event=None):
        constraint=self.goal_vars['kind'].get()=='Constraint'
        rules=('<=','>=','between') if constraint else ('maximize','minimize','target')
        self.goal_widgets['rule'].configure(values=rules)
        if self.goal_vars['rule'].get() not in rules:self.goal_vars['rule'].set(rules[0])

    def _goal_lines(self,widget):
        return [line.strip() for line in widget.get('1.0','end').splitlines() if line.strip()]

    def _source_pins(self):
        return [str(p) for p in ((self.source or {}).get('pins') or [])]

    def _custom_pins(self):
        return bool((self.source or {}).get('custom_pins'))

    def _goal_update_pin_widgets(self):
        """Show one pin selector per pin the chosen metric needs."""
        metric=self.goal_vars['metric'].get();pins=self._source_pins()
        count=PIN_METRIC_COUNTS.get(metric,0) if len(pins)>=2 else 0
        custom=self._custom_pins()
        values=tuple(pins) if custom else ('',)+tuple(pins)
        for i,(label,box) in enumerate(zip(self.goal_pin_labels,self.goal_pin_widgets)):
            if i<count:
                label.configure(text=PIN_LABELS[count][i]);box.configure(values=values);label.grid();box.grid()
                if self.goal_pin_vars[i].get() not in values:self.goal_pin_vars[i].set('')
            else:label.grid_remove();box.grid_remove()
        if not count:self.goal_pin_frame.grid_remove();self.goal_pin_hint.set('');return
        self.goal_pin_frame.grid()
        self.goal_pin_hint.set(('Pins (required): ' if custom else 'Pins (all blank = default winding pair): ')+
                               ('differential +, \u2212; other pins open' if count==2 else 'two differential pairs'))

    def _goal_pins_from_editor(self,metric):
        """Pins chosen in the editor, ``None`` for the default winding pair."""
        pins=self._source_pins();count=PIN_METRIC_COUNTS.get(metric,0) if len(pins)>=2 else 0
        if not count:
            if self._custom_pins():raise ValueError('The layout uses custom leg pins, but metric %s cannot be assigned to pins.' % metric)
            return None
        chosen=[var.get().strip() for var in self.goal_pin_vars[:count]]
        if not any(chosen):
            if self._custom_pins():raise ValueError('The layout uses custom leg pins; choose %d pins for %s.' % (count,metric))
            return None
        if not all(chosen):
            raise ValueError('Choose all %d pins for %s%s.' % (count,metric,'' if self._custom_pins() else ', or leave them all blank for the default winding pair'))
        return check_pins(metric,chosen,pins)

    def _goal_pin_problem(self,goal):
        """Why a parsed goal no longer fits the synced layout's pins, or None."""
        pins=goal.get('pins');source=self.source or {}
        if pins:
            available=source.get('pins')
            missing=[p for p in pins if available is not None and p not in available]
            if missing:return 'pins %s are not in the synced layout' % ', '.join(missing)
            try:check_pins(goal['metric'],pins)
            except ValueError as exc:return str(exc)
        elif source.get('custom_pins'):return 'custom leg pins need assigned pins'
        return None

    def _goal_sync_tree(self):
        for item in self.goal_tree.get_children():self.goal_tree.delete(item)
        problems=[]
        for prefix,widget,constraint in (('o',self.objectives,False),('c',self.constraints,True)):
            for index,line in enumerate(self._goal_lines(widget)):
                tags=()
                try:
                    g=self._parse_goals(line,constraint,strict=False)[0];rule=g.get('operator',g.get('direction'));val=g.get('limit',g.get('target',''))
                    unit=_value_unit(g['metric']);shown=lambda x:_scaled_text(x,1000) if unit else str(x)
                    if isinstance(val,list):val='%s : %s' % (shown(val[0]),shown(val[1]))
                    elif val!='':val=shown(val)
                    if unit and val!='':val='%s %s' % (val,unit)
                    values=('Limit' if constraint else 'Goal',metric_key(g),format(g['frequency_hz']/1e9,'.12g'),{'maximize':'highest','minimize':'lowest','target':'close to'}.get(rule,GOAL_TEXT.get(rule,rule)),str(val))
                    problem=self._goal_pin_problem(g)
                    if problem:tags=('pin_error',);problems.append('%s: %s' % (metric_key(g),problem))
                except (ValueError,IndexError):values=('Invalid',line,'','','')
                self.goal_tree.insert('', 'end',iid='%s:%s' % (prefix,index),values=values,tags=tags)
        self._goal_problems=problems
        if problems:self.goal_status.set('Pins need attention (red rows): '+'; '.join(problems))

    def _goal_selected(self,event=None):
        selected=self.goal_tree.selection()
        if not selected:return
        prefix,index=selected[0].split(':');constraint=prefix=='c';widget=self.constraints if constraint else self.objectives
        try:g=self._parse_goals(self._goal_lines(widget)[int(index)],constraint,strict=False)[0]
        except (ValueError,IndexError):self.goal_status.set('Invalid text row: open Edit as text to correct it.');return
        self.goal_vars['kind'].set('Constraint' if constraint else 'Objective');self._goal_kind_changed()
        self.goal_vars['metric'].set(g['metric']);self.goal_vars['frequency'].set(format(g['frequency_hz']/1e9,'.17g'))
        pins=g.get('pins') or []
        for i,var in enumerate(self.goal_pin_vars):var.set(pins[i] if i<len(pins) else '')
        self.goal_vars['rule'].set(g.get('operator',g.get('direction')));value=g.get('limit',g.get('target',''))
        shown=lambda x:_scaled_text(x,1000) if _value_unit(g['metric']) else str(x)
        self.goal_vars['low'].set(shown(value[0] if isinstance(value,list) else value));self.goal_vars['high'].set(shown(value[1]) if isinstance(value,list) else '')
        problem=self._goal_pin_problem(g)
        if problem:self.goal_status.set('%s: %s; choose pins and Update selected.' % (metric_key(g),problem))

    def _goal_apply(self,update=False):
        try:
            selected=self.goal_tree.selection();kind=self.goal_vars['kind'].get();constraint=kind=='Constraint';prefix='c' if constraint else 'o'
            if update and (not selected or selected[0].split(':')[0]!=prefix):raise ValueError('Select a row of the same type to update.')
            metric=self.goal_vars['metric'].get();freq=_number(self.goal_vars['frequency'].get(),'Frequency (GHz)')*1e9
            pins=self._goal_pins_from_editor(metric);key=metric_key(dict(metric=metric,pins=pins))
            get=lambda k:self.v[k].get()
            freqs=solver_frequencies(get,self._active_solver)
            matches=[f for f in freqs if abs(f-freq)<=max(abs(f)*1e-12,1e-12)]
            if len(matches)!=1:raise ValueError('Choose one of the simulated frequencies (EM settings, Frequency).')
            freq=matches[0];rule=self.goal_vars['rule'].get();low=self.goal_vars['low'].get().strip();high=self.goal_vars['high'].get().strip()
            if _value_unit(metric):low,high=_scaled_text(low,.001),_scaled_text(high,.001)
            value=(low+':'+high) if constraint and rule=='between' else low
            line='%s, %.17g, %s' % (key,freq,rule)
            if constraint or rule=='target':line+=', '+value
            widget=self.constraints if constraint else self.objectives;lines=self._goal_lines(widget)
            if update:
                index=int(selected[0].split(':')[1]);old=self._parse_goals(lines[index],constraint,strict=False)[0];scale=old.get('scale',1.0)
                if scale!=1.0:line+=(', , ' if not constraint and rule!='target' else ', ')+str(scale)
            goal=self._parse_goals(line,constraint)[0]
            for other_index,other in enumerate(lines):
                if update and other_index==index:continue
                try:existing=self._parse_goals(other,constraint,strict=False)[0]
                except (ValueError,IndexError):continue
                if _same_goal(goal,existing):
                    raise ValueError('%s %s at %.6g GHz; use different pins or frequency%s.' % (
                        'Limits already has' if constraint else 'Goals already has',key,freq/1e9,' (or one between limit)' if constraint else ''))
            if update:lines[index]=line
            else:lines.append(line)
            widget.delete('1.0','end');widget.insert('1.0','\n'.join(lines));self._goal_sync_tree();self._refresh_chart_choices();self._refresh_results()
            problems=getattr(self,'_goal_problems',[])
            self.goal_status.set('Saved.'+(' %d row(s) still need pins (red).' % len(problems) if problems else ''))
        except (ValueError,IndexError) as exc:self.goal_status.set(str(exc))

    def _goal_remove(self):
        selected=self.goal_tree.selection()
        if not selected:self.goal_status.set('Select a row to remove.');return
        prefix,index=selected[0].split(':');widget=self.constraints if prefix=='c' else self.objectives;lines=self._goal_lines(widget);del lines[int(index)]
        widget.delete('1.0','end');widget.insert('1.0','\n'.join(lines));self._goal_sync_tree();self._refresh_chart_choices();self._refresh_results()
        if not getattr(self,'_goal_problems',[]):self.goal_status.set('Row removed.')

    def _settings_card(self,parent,key,title):
        card=ui_kit.Collapsible(parent,title);card.pack(fill='x',pady=(0,12))
        note=tk.StringVar(value='')
        ttk.Label(card.body,textvariable=note,style='Note.TLabel',wraplength=350,justify='left').grid(row=0,column=0,columnspan=3,sticky='w',pady=(0,6))
        body=ttk.Frame(card.body);body.grid(row=1,column=0,columnspan=3,sticky='ew')
        self.section_widgets[key]=dict(card=card,body=body,note=note)
        return body

    def _build_results(self):
        right=ttk.Panedwindow(self,orient='vertical');right.grid(row=1,column=1,sticky='nsew',padx=(0,16));self.results_pane=right
        charts=ttk.Frame(right);charts.columnconfigure(0,weight=1);charts.rowconfigure(2,weight=1,minsize=200);right.add(charts,weight=3)
        toolbar=ttk.Frame(charts);toolbar.grid(row=0,column=0,sticky='ew',pady=(0,6));self.chart_manager=toolbar
        self.manager_open=tk.BooleanVar(value=False)
        self.chart_toolbar_buttons=[]
        for index,(label,command,style,help) in enumerate((('New chart…',self.new_chart,'Bar.TButton','Choose what to plot; press again to close.'),('Edit…',self.edit_chart,'Bar.TButton','Change what the chart in use shows; press again to close.'),
                ('Remove',self.delete_chart,'Bar.TButton','Remove the chart in use.  The results stay.'),('Goal against goal',self.add_all_pairs,'Bar.TButton','One chart for every pair of goals of an optimization.'),
                ('Reset zoom',self.reset_chart,'Bar.TButton','Show all points again.'),('Export CSV…',self.export_csv,'Bar.TButton','Write the points of the chart in front to a CSV file.'))):
            button=ttk.Button(toolbar,text=label,command=command,style=style);button.pack(side='left',padx=(0,4));ui_kit.Tooltip(button,help)
            self.chart_toolbar_buttons.append(button)
            if label=='Goal against goal':self.pairs_button=button
        self.new_button,self.edit_button=self.chart_toolbar_buttons[:2];self.edit_button.configure(state='disabled')
        self.only_fit=tk.BooleanVar(value=False)
        self.only_fit_check=ttk.Checkbutton(toolbar,text='Only fit comparison',variable=self.only_fit,command=self._toggle_fit_only)
        self._build_chart_editor(charts)
        graph=ttk.Frame(charts);graph.grid(row=2,column=0,sticky='nsew');graph.rowconfigure(0,weight=1);graph.columnconfigure(0,weight=1)
        self.chart_notebook=ttk.Notebook(graph);self.chart_notebook.grid(row=0,column=0,sticky='nsew')
        self.chart_notebook.bind('<<NotebookTabChanged>>',self._chart_selected)
        self.empty_text=tk.StringVar(value='')
        self.empty_label=ttk.Label(graph,textvariable=self.empty_text,style='Muted.TLabel',background=fw.PLOT_BG,anchor='center',justify='center');self.empty_label.grid(row=0,column=0,sticky='nsew')
        table=ttk.Frame(right,padding=(0,8,0,0));table.rowconfigure(1,weight=1);table.columnconfigure(0,weight=1);right.add(table,weight=2)
        controls=ttk.Frame(table);controls.grid(row=0,column=0,columnspan=2,sticky='ew',pady=(0,6));self.frequency_controls=controls
        ttk.Label(controls,text='Results at').pack(side='left')
        self.sample_frequency=tk.StringVar(value='');self.frequency_combo=ui_kit.ChoiceBox(controls,self.sample_frequency,values=(),show=_ghz_text,width=9);self.frequency_combo.pack(side='left',padx=(6,4))
        self.frequency_combo.bind('<<ComboboxSelected>>',lambda e:self._refresh_results())
        self.legend_chips={}
        for state,label,help in (('optimal','Best','No other result is better in every goal.'),('feasible','Meets limits','Every limit is met.'),('infeasible','Misses a limit','At least one limit is not met.'),('fail','Failed','No result: failed, rejected or cancelled.')):
            chip=tk.Label(controls,text=label,bg=ROW_COLORS[state][0],fg=ROW_COLORS[state][1],font=ui_kit.fonts(self)['small'],padx=7,pady=1);self.legend_chips[state]=chip;ui_kit.Tooltip(chip,help)
        self.result_target=tk.StringVar(value='')
        self.result_buttons=[]
        for label,action,help in reversed((('Create layout','regenerate_layout','Write the layout of the selected result to the library.'),('Create schematic','fit_schematic','Fit an equivalent circuit to the selected result and create its schematic and symbol.'),('Open SNPFit','open_snpfit','Look at the S-parameters of the selected result.'),('Use in Passive_TOP','use_in_passive','Put the coil of the selected result into a magnetic of the Passive_TOP page.'))):
            button=ttk.Button(controls,text=label,style='Small.TButton',command=self.use_in_passive if action=='use_in_passive' else lambda a=action:self._start_result_action(a));button.pack(side='right',padx=(2,0));self.result_buttons.insert(0,button)
            ui_kit.Tooltip(button,lambda text=help:text+'\n\n'+self.result_target.get())
        self.result_cancel_button=ttk.Button(controls,text='Cancel',style='Small.TButton',command=self._cancel_result_action,state='disabled')
        self.results=ttk.Treeview(table,show='tree headings',selectmode='browse',height=4)
        self._pin_keys=None;self._configure_result_columns(())
        self.results.grid(row=1,column=0,sticky='nsew');vs=ttk.Scrollbar(table,command=self.results.yview);vs.grid(row=1,column=1,sticky='ns');hs=ttk.Scrollbar(table,orient='horizontal',command=self.results.xview);hs.grid(row=2,column=0,sticky='ew');self.results.configure(yscrollcommand=vs.set,xscrollcommand=hs.set)
        self.results.tag_configure('warning',foreground=fw.WARN)
        for state,(background,foreground) in ROW_COLORS.items():self.results.tag_configure(state,background=background,foreground=foreground)
        self.results.bind('<<TreeviewSelect>>',lambda e:self._selection_changed());self.results.bind('<Button-3>',self._popup)
        self._update_display_columns()
        self.menu=tk.Menu(self,tearoff=False);self._menu_index={}
        for key,label,command in (('solver','View solver log',lambda:self.view_candidate_log('solver')),('flux','View Flux run log',lambda:self.view_candidate_log('flux')),
                                  ('setup','View setup / error log',lambda:self.view_candidate_log('setup')),('stream','View strmout (stream) log',lambda:self.view_candidate_log('stream')),
                                  ('folder','Open run folder',self.open_run_folder),(None,None,None),
                                  ('details','Details',self.candidate_details),('export','Export for other tools…',lambda:self.open_export and self.open_export()),('snp','Copy SNP path',self.copy_snp),('layout','Copy layout name',self.copy_layout_identity)):
            if key is None:self.menu.add_separator();continue
            self.menu.add_command(label=label,command=command);self._menu_index[key]=self.menu.index('end')

    def _browse_path(self, key):
        item=self._profile()
        path=filedialog.askopenfilename(parent=self,title=item.tech_title if key=='techfile' and item else None)
        if path:self.v[key].set(path);self._paths_edited()

    def _browse_layer_map(self):
        path=filedialog.askopenfilename(parent=self,title='Choose the stream layer map (layer purpose gdsLayer gdsDatatype)')
        if path:
            self.v['layer_map'].set(path);self._refresh_layer_status()

    def _refresh_layer_status(self):
        """Show the layer map that would be used and where it comes from (worker thread; reading cds.lib / directories)."""
        source=self.source or {}
        technology=(source.get('identity') or {}).get('technology')
        if not technology:
            self.layer_map_text.set('');return
        runtime=copy.deepcopy(source.get('runtime') or {});explicit=self.v['layer_map'].get().strip();solver=self._active_solver
        self._layer_generation+=1;generation=self._layer_generation
        self.layer_map_text.set('Layer map: detecting…')
        results=self._layer_queue
        def worker():
            try:
                from emx_adapter import layer_map_status
                results.put((generation,layer_map_status(technology,runtime,explicit or None,solver)))
            except Exception as exc:results.put((generation,dict(path=None,source=None,candidates=[],error=str(exc))))
        threading.Thread(target=worker,daemon=True).start()

    def _drain_layer_status(self):
        while True:
            try:generation,result=self._layer_queue.get_nowait()
            except queue.Empty:break
            if generation!=self._layer_generation:continue
            if result.get('error'):self.layer_map_text.set('Layer map: none found. '+result['error'][:600])
            else:
                more=len(result.get('candidates') or [])
                self.layer_map_text.set('Layer map in use: %s (source: %s%s)'%(result['path'],result['source'],'; %d candidates, all listed in flux_run.log'%more if more>1 else ''))

    def _path_keys(self):
        solver=self._active_solver
        return (solver+'_executable','techfile') if solver!='emx' else ('emx_executable','process_file')

    def _paths_edited(self,event=None):
        """A path was typed, chosen or cleared: look again with it; a cleared field goes back to the file found
        automatically."""
        if self._active_solver!='emx' or not self.source or self.is_running:return
        if not all(self.v[key].get().strip() for key in ('emx_executable','process_file')):self._discovery_request=None
        self._discover_paths(self.source)

    def _show_path_origins(self,*args):
        """'automatic' or 'by hand' beside the solver program and the process file (EMX only)."""
        found=getattr(self,'_process_found',None) or {}
        for origin,key in zip(getattr(self,'path_origins',()),('emx_executable','process_file')):
            value=self.v[key].get().strip() if self._active_solver=='emx' else ''
            text='' if not value else 'automatic' if value==self._auto_paths.get(key) else 'by hand'
            if text=='automatic' and key=='process_file' and found.get('source')=='user' and found.get('path')==value:text='environment'
            origin.set(text)

    def _reset_auto_paths(self):
        for key in ('emx_executable','process_file'):self.v[key].set('')
        self._auto_paths={}
        self._discovery_request=None
        if self.source:self._discover_paths(self.source)

    def _discover_paths(self, source):
        if hasattr(self,'layer_map_text'):self._refresh_layer_status()
        if getattr(self,'_active_solver','emx')!='emx':
            self.discovery_text.set(self._profile().discovery_text);return
        identity=copy.deepcopy(source.get('identity') or {})
        technology=identity.get('technology')
        if not technology:
            self._discovery_generation+=1;self._discovery_request=None
            self.discovery_text.set('The library has no attached technology: choose the files by hand.');return
        runtime=copy.deepcopy(source.get('runtime') or {})
        snapshot={key:self.v[key].get().strip() for key in ('emx_executable','process_file')}
        overrides={key:value for key,value in snapshot.items() if value and value != self._auto_paths.get(key)}
        request=(identity,runtime,overrides)
        if request == self._discovery_request:
            return
        self._discovery_request=request
        self._discovery_generation+=1; generation=self._discovery_generation
        self.discovery_text.set('Looking for the solver files…')
        results=self._discovery_queue
        def worker():
            try:
                from emx_adapter import discover_config
                result=discover_config(technology,runtime,overrides)
                results.put((generation,snapshot,result,None))
            except Exception as exc:results.put((generation,snapshot,None,str(exc)))
        threading.Thread(target=worker,daemon=True).start()

    def _drain_discovery(self):
        while True:
            try:generation,snapshot,result,error=self._discovery_queue.get_nowait()
            except queue.Empty:break
            if generation != self._discovery_generation:continue
            if error:
                self._discovery_request=None
                self._files_problem='EMX files: '+error
                self.discovery_text.set('Not found: '+error);continue
            for key in ('emx_executable','process_file'):
                current=self.v[key].get().strip()
                if current == snapshot[key] and (not current or current == self._auto_paths.get(key)):
                    self._auto_paths[key]=result.get(key) or '';self.v[key].set(result.get(key) or '')
            self._process_found=result.get('process');self._files_problem=''
            # the hand-off's frequency note stays visible after path detection (C-23)
            self.discovery_text.set(' '.join(x for x in (discovery_summary(result),getattr(self,'_em_hint_note','')) if x))

    EM_HINT_FIELDS=('freq_mode','freq_values','freq_start','freq_stop','freq_amount')

    def _apply_em_hint(self,source):
        """A DS hand-off's em_hint fills the solver frequencies the first time that hand-off (its id) is shown (low
        point included).  All the frequency fields -- mode, list, linear start / stop / count -- are remembered per
        hand-off: coming back to A after B restores A's own (possibly edited) values, never the recommendation."""
        if getattr(self,'_active_solver','emx')!='emx':return
        handoff=source.get('ds_handoff') or {}
        hint=handoff.get('em_hint')
        ident=handoff.get('id')
        if not hint and not ident:return
        key=json.dumps(['id',ident]) if ident else json.dumps(['hint',hint],sort_keys=True,default=str)
        active=getattr(self,'_em_hint_applied',None)
        if key == active:return
        saved=getattr(self,'_em_hint_saved',None)
        if saved is None:saved=self._em_hint_saved={}
        if active:saved[active]={f:self.v[f].get() for f in EMXPage.EM_HINT_FIELDS if f in self.v}
        if key in saved:               # what this hand-off had when it was left comes back, hint or not
            self._em_hint_applied=key
            for field,value in saved[key].items():self.v[field].set(value)
            return
        import ds_handoff
        freqs=ds_handoff.em_hint_frequencies(hint)
        self._em_hint_applied=key
        if not freqs:return
        self.v['freq_mode'].set('list');self.v['freq_values'].set(' '.join('%.12g' % f for f in freqs))
        self._em_hint_note='Solver frequencies from the DS hand-off: %d points, %.3g-%.3g GHz.' % (len(freqs),freqs[0]/1e9,freqs[-1]/1e9)
        self.discovery_text.set(self._em_hint_note+' Edit them under Frequency.')

    def refresh_source(self):
        if self.is_running:return
        try:
            source=copy.deepcopy(self.get_source())
            if not isinstance(source,dict) or not isinstance(source.get('fields'),list):raise ValueError('Invalid source metadata.')
        except Exception as exc:
            self._discovery_generation+=1;self._discovery_request=None;self.source=None;self.source_text.set(str(exc));self.source_label.configure(style='Warn.TLabel');self.pin_text.set('Pins: draw a layout first.');self._render_fields()
            self.goal_pin_notice.grid_remove();self._goal_update_pin_widgets();return
        old_model=self.source_model
        new_model=source.get('design',{}).get('model')
        if old_model and old_model != new_model:
            self.axes={};self.objectives.delete('1.0','end');self.constraints.delete('1.0','end');self._clear_charts()
        self.source=source;self.source_model=new_model
        identity=source.get('identity') or {}
        discovery_identity=(copy.deepcopy(identity),copy.deepcopy(source.get('runtime') or {}))
        if discovery_identity != self._discovery_identity:
            for key,old in self._auto_paths.items():
                if self.v[key].get().strip() == old:self.v[key].set('')
            self._auto_paths={}
            self._discovery_identity=discovery_identity
        contract=source.get('port_contract') or {}
        terminals=contract.get('terminals',[])
        self.pin_text.set('Pins: '+', '.join('%s (%s)' % (t.get('name','?'),t.get('kind','?')) for t in terminals)+'.  Each is a port of the S-parameters (s%dp).' % len(terminals) if terminals else 'Pins: draw a layout first.')
        self._discover_paths(source)
        self._apply_em_hint(source)
        workspace=source.get('identity',{}).get('workspace')
        if workspace:
            output=self.v['output'].get().strip()
            suggested=str(Path(workspace) / runtime_config.RUNTIME_FOLDER / 'emx_campaigns')
            if not output or output == self.auto_output:
                self.v['output'].set(suggested)
            self.auto_output=suggested
        valid={f['name'] for f in source['fields']}
        self.axes={k:v for k,v in self.axes.items() if k in valid}
        design=source.get('design',{})
        metrics=source.get('definition',{}).get('emx_metrics') or []
        if source.get('custom_pins'):metrics=list(METRICS)
        if metrics:
            self.goal_help.set(GOAL_HELP)
            self.goal_widgets['metric'].configure(values=metrics)
            if self.goal_vars['metric'].get() not in metrics:self.goal_vars['metric'].set(metrics[0])
        if source.get('custom_pins'):self.goal_pin_notice.grid()
        else:self.goal_pin_notice.grid_remove()
        self._goal_update_pin_widgets()
        self.source_label.configure(style='TLabel');self.source_text.set('Layout %s / %s' % (design.get('library',''),design.get('cell','')))
        self._render_fields();self._estimate();self._update_display_columns();self._goal_sync_tree();self._refresh_chart_choices()

    def _render_fields(self):
        chosen=self.field_tree.selection()
        for child in self.field_tree.get_children():self.field_tree.delete(child)
        for field in (self.source or {}).get('fields',[]):
            name=field['name'];axis=self.axes.get(name)
            self.field_tree.insert('', 'end', iid=name, text=field.get('label',name),values=(_now_text(field), _axis_text(axis) if axis else '',''),tags=('varied',) if axis else ())
        order=self.field_tree.get_children();numbers=_pair_numbers(self.axes,order)
        for name in order:
            if name in numbers:self.field_tree.set(name,'pair',numbers[name])
        self.pair_note.set('\n'.join('Pair %d: %s change together.' % (number,', '.join(self.field_tree.item(n,'text') for n in order if numbers.get(n)==number))
                                      for number in sorted(set(numbers.values()))))
        if numbers:self.pair_label.grid()
        else:self.pair_label.grid_remove()
        kept=[name for name in chosen if self.field_tree.exists(name)]
        if kept:self.field_tree.selection_set(kept)
        self._show_range_rows()

    def _selected_field(self,event=None):
        self._show_range_rows()
        ids=self.field_tree.selection()
        if not ids or not self.source:
            self.edit_title.set('Select a parameter above to give it a range.');return
        name=ids[0];field=next((f for f in self.source['fields'] if f['name']==name),None)
        if not field:return
        label=field.get('label',name)
        self.edit_title.set('%s — now %s' % (label,_now_text(field,True)) if len(ids)==1 else
                            '%s parameters.  Use this range gives all of them the same values; Pair sweeps their own ranges together.' % len(ids))
        if self.active_field==name and event is not None and getattr(self,'_edited_axis',None)==self.axes.get(name):return
        axis=self.axes.get(name);low,high=_suggested_range(field)
        defaults=dict(sampling='choices' if field.get('type') in ('bool','enum') or field.get('current') is None and low=='' else 'linear',minimum=low,maximum=high,count=3,step=1,values='')
        if field.get('type') in ('bool','boolean'):defaults['values']='false,true'
        elif field.get('type') in ('enum','choice','select','string','str') or field.get('options') or field.get('choices'):
            defaults['sampling']='choices'
            defaults['values']=','.join(str(x.get('id', x.get('value'))) if isinstance(x,dict) else str(x) for x in (field.get('options') or field.get('choices') or []))
        elif field.get('current') is None and low=='':defaults['values']='none'
        defaults.update(axis or {})
        if isinstance(defaults.get('values'),list):defaults['values']=','.join('none' if v is None else str(v).lower() if isinstance(v,bool) else str(v) for v in defaults['values'])
        for k,var in self.edit.items():var.set(str(defaults.get(k,'')))
        self.active_field=name;self._edited_axis=copy.deepcopy(axis)

    def set_axis(self):
        if not self.source:return
        ids=self.field_tree.selection()
        if not ids:return
        try:
            fields={f['name']:f for f in self.source['fields']}
            proposed=copy.deepcopy(self.axes)
            for name in ids:proposed[name]=axis_from_editor(fields[name],dict({k:v.get() for k,v in self.edit.items()},group=self.axes.get(name,{}).get('group') or ''))
            problem=_pair_problem(fields,proposed)
            if problem:raise ValueError(problem+'  Select all of them for one range, or Unpair first.')
            from emx_search import SearchSpace
            SearchSpace(self.source['fields'],list(proposed.values()))
            self.axes=proposed;self._render_fields();self._estimate();self._refresh_chart_choices()
        except Exception as exc:messagebox.showerror('Invalid parameter range',str(exc),parent=self)

    def remove_axis(self):
        for name in self.field_tree.selection():self.axes.pop(name,None)
        left=_pair_numbers(self.axes)
        for name,axis in self.axes.items():
            if name not in left and axis.get('group'):axis['group']=''
        self._render_fields();self._estimate();self._refresh_chart_choices()

    def _estimate(self):
        try:
            from emx_search import SearchSpace
            self._combinations=SearchSpace((self.source or {}).get('fields',[]),list(self.axes.values())).size
        except Exception as exc:
            self._combinations=None;self.estimate.set('Range error: %s' % exc)
        self._update_start_label()

    def _parse_goals(self, text, constraint=False, strict=True):
        """Parse goal lines ``metric[pins], Hz, rule, value, scale``.

        ``strict`` also checks pins against the synced layout and requires pins
        for custom leg-pin layouts; the goal table parses leniently so stale
        rows can be shown and repaired.
        """
        result=[]
        source=self.source or {}
        for number,line in enumerate(text.strip().splitlines(),1):
            if not line.strip():continue
            parts=_split_goal_line(line)
            if len(parts)<3 or len(parts)>5:raise ValueError('Goal line %s requires metric, Hz, direction/operator, optional value and scale.' % number)
            metric,pins=parse_metric_key(parts[0])
            if metric not in METRICS:raise ValueError('Unknown metric on line %s.' % number)
            if pins is not None:
                try:check_pins(metric,pins,source.get('pins') if strict else None)
                except ValueError as exc:raise ValueError('Goal line %s: %s' % (number,exc))
            else:
                if strict and source.get('custom_pins'):
                    raise ValueError('Goal line %s: the layout uses custom leg pins; assign pins, e.g. %s.' % (number,'k[a,b,c,d]' if metric=='k' else metric+'[pin_1,pin_2]'))
                allowed=source.get('definition',{}).get('emx_metrics')
                if allowed and metric not in allowed:raise ValueError('Metric %s is unavailable for this model; choose %s.' % (metric, ', '.join(allowed)))
            freq=_number(parts[1],'Goal frequency');op=parts[2].lower()
            if freq<=0:raise ValueError('Goal frequency must be positive.')
            if constraint:
                if op not in ('<=','>=','between') or len(parts)<4:raise ValueError('Constraint needs <=, >= or between and a limit.')
                limit=[_number(p,'Limit') for p in parts[3].split(':')] if op=='between' else _number(parts[3],'Limit')
                if op=='between' and (len(limit)!=2 or limit[0]>limit[1]):raise ValueError('Between requires ordered low:high limits.')
                row=dict(metric=metric,frequency_hz=freq,operator=op,limit=limit)
                if pins:row['pins']=pins
            else:
                if op not in ('minimize','maximize','target'):raise ValueError('Direction must be minimize, maximize or target.')
                row=dict(metric=metric,frequency_hz=freq,direction=op)
                if pins:row['pins']=pins
                if op=='target':
                    if len(parts)<4 or not parts[3]:raise ValueError('Target requires a value.')
                    row['target']=_number(parts[3],'Target')
            row['scale']=_number(parts[4],'Scale') if len(parts)>4 and parts[4] else 1.0
            if row['scale']<=0:raise ValueError('Scale must be positive.')
            result.append(row)
        return result

    def config(self,single=False):
        """Page settings as a campaign config; single=True is one sweep candidate with no axis."""
        get=lambda k:self.v[k].get().strip()
        solver=getattr(self,'_active_solver','emx')
        mode=self.mode.get();single=single or mode=='single'
        if single:mode='sweep'
        freqs=solver_frequencies(get,solver)
        objectives=self._parse_goals(self.objectives.get('1.0','end'))
        constraints=self._parse_goals(self.constraints.get('1.0','end'),True)
        if mode=='optimize' and not objectives:raise ValueError('An optimization needs at least one goal.')
        for kind,goals in (('Objective',objectives),('Constraint',constraints)):
            for index,goal in enumerate(goals):
                if any(_same_goal(goal,other) for other in goals[:index]):
                    raise ValueError('%s %s at %s Hz appears twice; use different pins or frequencies.' % (kind,metric_key(goal),goal['frequency_hz']))
        for goal in objectives+constraints:
            frequency=goal['frequency_hz']
            if sum(abs(f-frequency)<=max(abs(frequency)*1e-12,1e-12) for f in freqs)!=1:
                raise ValueError('Goal frequency %s is not one of the simulated frequencies. Change the goal or the EM settings.' % _ghz_text(frequency))
        if solver!='emx':
            item=em_solver.profile(solver);own=item.page_settings(get,True)
            for key,label in (('start_ghz','Start (GHz)'),('step_ghz','Step (GHz)'),('stop_ghz','Stop (GHz)')):own[key]=_number(own[key],label)
            emx=dict(solver=solver,edge_um=_number(get('edge'),'Edge'),thickness_um=_number(get('thickness'),'Thickness'),via_merge_um=_number(get('via'),'Via merge'),frequencies_hz=freqs,
                     parallel=_number(get('parallel'),'Threads',True),timeout_seconds=_number(get('timeout'),'Timeout'),
                     equal_current=self.equal_current.get(),temperature_c=get('temperature'))
            emx[solver+'_executable']=get(solver+'_executable');emx[solver]=own
        else:
            emx=dict(edge_um=_number(get('edge'),'Edge'),thickness_um=_number(get('thickness'),'Thickness'),via_merge_um=_number(get('via'),'Via merge'),three_d=self.three_d.get(),frequencies_hz=freqs,extra_options=get('extra'),options_text=get('extra'),emx_executable=get('emx_executable'),process_file=get('process_file'),parallel=_number(get('parallel'),'Threads',True),memory_mb=_number(get('memory'),'Memory',True),timeout_seconds=_number(get('timeout'),'Timeout'))
            found=getattr(self,'_process_found',None) or {}
            if found.get('path') and found['path']==emx['process_file']==self._auto_paths.get('process_file'):
                emx['process_found']={key:found.get(key) for key in ('path','source','found_by')}   # the run records it as found, not as chosen
            if getattr(self,'equal_current',None) is not None and self.equal_current.get():emx['equal_current']=True
        if 'layer_map' in self.v and get('layer_map'):emx['layer_map']=get('layer_map')
        if getattr(self,'run_mode',None) is not None and self.run_mode.get()!='local':
            emx['run']=self._run_fields(get)
        # A single candidate never uses the optimizer: keep its inputs out of validation.
        optimizer={} if single else dict(algorithm=self.opt['algorithm'].get(),population=_number(self.opt['population'].get(),'Population',True),generations=_number(self.opt['generations'].get(),'Generations',True),seed=_number(self.opt['seed'].get(),'Seed',True))
        return dict(mode=mode,axes=[] if single else copy.deepcopy(list(self.axes.values())),emx=emx,objectives=objectives,constraints=constraints,optimizer=optimizer,concurrency=_number(get('concurrency'),'Concurrency',True),output_dir=get('output'),cleanup_intermediates=self.cleanup.get())

    def load_results(self):
        if self.is_running or self._result_worker or self._loading:return
        directory=filedialog.askdirectory(parent=self,title='Choose campaign results folder')
        if directory:self._load_results_from_dir(directory)

    def _load_results_from_dir(self,directory):
        if self.is_running or self._result_worker or self._loading:return
        self._loading=True;self._load_generation+=1;generation=self._load_generation
        current=copy.deepcopy(self.source);results=self._load_queue
        self.status.set('Reading campaign results…');self._result_buttons_update()
        def work():
            try:
                from result_data import load_campaign
                results.put((generation,directory,load_campaign(directory,current),None))
            except Exception as exc:results.put((generation,directory,None,str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def _drain_loaded_results(self):
        try:generation,directory,snapshot,error=self._load_queue.get_nowait()
        except queue.Empty:return
        if generation!=self._load_generation:return
        self._loading=False
        if error:
            self._result_buttons_update();self.status.set('Could not load campaign results.')
            messagebox.showerror('Load Results',error,parent=self);return
        self._history_flush()
        history=snapshot.get('history')
        self._result_revision+=1;self._hydrate_state={};self._clear_fit_tabs();self._auto_chart=True
        self.rows={};self.pareto_ids=[];self.results.delete(*self.results.get_children())
        self.sample_frequency.set('');self.frequency_combo.configure(values=())
        self.campaign=SimpleNamespace(source=snapshot['source'],config=snapshot['config'],run_id='history-'+uuid.uuid4().hex,is_running=False,loaded=True,events=queue.Queue(),output_dir=str(directory))
        self._history_id=None
        if history:self._clear_charts()
        else:self._drop_foreign_charts(snapshot['config'])
        self.log_lines=['Loaded campaign %s from %s; metrics are reconstructed from retained SNP files.' % (snapshot.get('original_run_id'),directory)]
        for row in snapshot['rows']:
            if history and row.get('metrics'):self._seed_row(row)
            self._add_row(row)
        shown=snapshot['config'].get('mode','sweep') if snapshot['config'].get('axes') else 'single'
        if self.mode.get()!=shown:self.mode.set(shown);self._mode_changed()      # the page is about the run it shows
        self._refresh_results();self._refresh_chart_choices()
        if history:
            self._history_id=history['id'];self._history_line=history;self._history_ws=snapshot['workspace']
            for spec in snapshot.get('charts') or []:self._new_chart(spec,spec.get('new_page',False))
            if self.charts:self._auto_chart=False
        self.update_plot();self._result_buttons_update();self._first_chart()
        self._loaded_note='Loaded %s results from %s.' % (len(snapshot['rows']),directory)
        if history:
            self._loaded_note='Loaded %s results of the %s run of %s.' % (len(snapshot['rows']),history_when(history),history.get('cell') or history.get('model') or 'this layout')
            gone=sum(1 for row in self.rows.values() if row.get('status')=='completed' and not os.path.isfile(row.get('snp_path') or ''))
            if gone:self._loaded_note+='  %d S-parameter file%s missing: layout, schematic and SNPFit need %s.' % (gone,' is' if gone==1 else 's are','it' if gone==1 else 'them')
        self._loaded_note+=solved_with(snapshot['config'])
        self._update_settings_summary()
        pending=any(row.get('_data_pending') for row in self.rows.values())
        self.status.set(self._loaded_note+('  Reading their S-parameters…' if pending else ''))

    def _chart_specs(self):
        """The charts as Save settings and the history keep them."""
        return [dict(copy.deepcopy(chart['spec']),legend_visible=chart['visible'].get(),new_page=chart is page.charts[0])
                for page in self.chart_pages for chart in page.charts]

    def _seed_row(self,row):
        """Stored metrics stand: the row is not read from its S-parameter file again."""
        ident=str(row['id']);self.rows[ident]=copy.deepcopy(row);self._hydrate_state[ident]=(self._snp_signature(row),0)

    def _history_workspace(self):
        workspace=self.get_workspace() if self.get_workspace else None
        return workspace or ((self.source or {}).get('identity') or {}).get('workspace') or None

    def _history_begin(self,campaign):
        self._history_ws=self._history_workspace();self._history_id=campaign.run_id
        self._history_line=dict(id=campaign.run_id,run_id=campaign.run_id,status='')

    def _history_save(self,final=True):
        """Keep the run on screen: its line at the first result, with table and charts once it has ended."""
        workspace=self._history_ws;campaign=self.campaign;folder=getattr(campaign,'output_dir',None)
        if not (self._history_id and workspace and campaign and folder):return
        config=campaign.config or {};rows=list(self.rows.values());old=self._history_line
        try:
            line=emx_history.summary(self._history_id,old.get('run_id'),old.get('folder') or folder,(campaign.source or {}).get('design'),config,rows=rows,status=old.get('status'))
            shown=emx_history.snapshot(campaign.source,config,rows,self.pareto_ids,self._chart_specs()) if final else None
            emx_history.save(workspace,line,shown)
        except (OSError,ValueError,TypeError) as exc:
            self.log_lines.append('Could not keep this run in the history: %s' % exc);return
        old['saved']=True
        self._history_refresh()

    def _history_flush(self):
        """Before other results take the screen: keep the charts chosen for these."""
        if self._history_id and self.rows and not self.is_running and not any(r.get('_data_pending') for r in self.rows.values()):self._history_save()

    def _history_refresh(self):
        """Read the list in the background."""
        workspace=self._history_workspace();self._history_listed=workspace
        self._history_generation+=1;generation=self._history_generation;results=self._history_queue
        if not workspace:
            self.history_panel.show([],'Past runs are listed once a workspace is open.');return
        def work():
            try:results.put((generation,emx_history.scan(workspace),None))
            except (OSError,ValueError,TypeError) as exc:results.put((generation,[],str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def _drain_history(self):
        if self._history_workspace()!=self._history_listed:self._history_refresh()
        self.history_panel.set_busy(bool(self.is_running or self._result_worker or self._loading))
        while True:
            try:generation,lines,error=self._history_queue.get_nowait()
            except queue.Empty:return
            if generation==self._history_generation:self.history_panel.show(lines,error or 'No runs yet.')

    def load_history(self,line):
        """Show a past run.  Nothing is simulated and the settings on the left stay."""
        if self.is_running or self._result_worker or self._loading:return
        workspace=self._history_listed
        if not workspace:return
        self._history_flush()
        self._loading=True;self._load_generation+=1;generation=self._load_generation
        current=copy.deepcopy(self.source);results=self._load_queue;line=dict(line)
        self.status.set('Reading the run…');self._result_buttons_update()
        def work():
            try:
                snapshot=emx_history.open_run(workspace,line,current)
                snapshot['workspace']=workspace
                results.put((generation,line.get('folder') or '',snapshot,None))
            except Exception as exc:results.put((generation,line.get('folder') or '',None,str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def delete_history(self,line):
        workspace=self._history_listed
        if not workspace:return
        current=self._history_id==line['id'] or getattr(self.campaign,'run_id',None)==line.get('run_id')
        if current and (self.is_running or self._result_worker):
            messagebox.showerror('Delete run','This run is in use: wait for it to finish or stop it first.',parent=self);return
        if not messagebox.askyesno('Delete run','Delete the run of %s (%s)?\n\nIts table and charts are removed from the history, and its run folder too when it is inside the runtime folder.  This cannot be undone.' % (history_when(line),line.get('cell') or line.get('model') or line['id']),parent=self):return
        try:note=emx_history.delete(workspace,line['id'])
        except (OSError,ValueError) as exc:
            messagebox.showerror('Delete run',str(exc),parent=self);self._history_refresh();return
        if current:
            self._history_id=None
            if line.get('folder') and not os.path.exists(line['folder']):self._clear_results()
        self.status.set('Run deleted.'+('  '+note if note else ''))
        self._history_refresh()

    def _clear_results(self):
        self._result_revision+=1;self._hydrate_state={};self._clear_fit_tabs();self._clear_charts()
        self.campaign=None;self.rows={};self.pareto_ids=[];self.results.delete(*self.results.get_children());self._update_settings_summary()
        self.sample_frequency.set('');self.frequency_combo.configure(values=())
        self._refresh_results();self._result_buttons_update();self._update_empty_text()

    def run_single(self):
        """One EMX candidate of the applied layout (no varying axis); same campaign files as a sweep."""
        self.start(single=True)

    def start(self,single=False):
        if self.is_running or self._result_worker or self._loading:return
        single=single or self.mode.get()=='single'
        try:
            self.refresh_source()
            if self.source is None:raise ValueError(self.source_text.get())
            config=self.config(single=single)
            from emx_search import SearchSpace
            space=SearchSpace(self.source['fields'],config['axes'])
            if config['mode']=='optimize' and not space.dimensions:raise ValueError('Give at least one parameter a range first.')
            if not config['output_dir']:raise ValueError('Choose a results folder (EM settings, Files).')
            from emx_campaign import Campaign
            campaign=Campaign(copy.deepcopy(self.source),copy.deepcopy(config))
            self._history_flush();self._history_id=None
            self._result_revision+=1;self._hydrate_state={}
            self._clear_fit_tabs();self._auto_chart=True;self._drop_foreign_charts(config)
            self.rows={};self.pareto_ids=[];self.results.delete(*self.results.get_children());self.log_lines=[];self.progress['value']=0
            self.sample_frequency.set('');self.frequency_combo.configure(values=());self._legend_signature=None;self.update_plot()
            self.last_completed=0;self.last_total=None
            self.progress.configure(mode='indeterminate');self.progress.start(80)
            self.campaign=campaign;campaign.start();self._update_settings_summary();self._history_begin(campaign);self.start_btn.configure(state='disabled');self.stop_btn.configure(state='normal');self.stop_btn.grid();self.status.set('Starting…');self._update_empty_text()
            self._update_video_button()
        except Exception as exc:
            self.progress.stop();self.progress.configure(mode='determinate',value=0)
            self.status.set('Not started: '+str(exc));messagebox.showerror('Cannot start',str(exc),parent=self)

    def stop(self):
        if self.is_running:
            self.campaign.cancel();self.status.set('Cancelling: waiting for the running simulations to stop…');self.stop_btn.configure(state='disabled')

    def request_close(self,callback):
        self._close_callback=callback
        if self.is_running:self.stop()
        if self._result_worker:self._cancel_result_action()
        if not self.is_running and not self._result_worker:
            self._close_callback=None;callback()

    def _poll(self):
        self._drain_discovery();self._drain_layer_status()
        self._drain_loaded_results()
        self._drain_hydrated()
        self._drain_history()
        try:
            progress = self._video_progress.get_nowait()
        except queue.Empty:
            pass
        else:
            if self._video_active and not self._result_cancel.is_set():
                self.status.set(progress)
        if self._drain_result_action():
            return
        if self.campaign:
            for _ in range(100):
                try:event=self.campaign.events.get_nowait()
                except queue.Empty:break
                self._event(event)
            if not self.is_running:
                while True:
                    try:self._event(self.campaign.events.get_nowait())
                    except queue.Empty:break
                self.start_btn.configure(state='disabled' if self._result_worker or self._loading else 'normal');self.stop_btn.configure(state='disabled');self.stop_btn.grid_remove()
                if self._close_callback and not self._result_worker:
                    callback=self._close_callback;self._close_callback=None;callback();return
        self._update_video_button()
        self._after=self.after(100,self._poll)

    def _event(self,event):
        if event.get('run_id') != getattr(self.campaign, 'run_id', None):return
        typ=event.get('type');message=event.get('message','')
        if typ in ('log','state','error') and message:
            self.log_lines.append(str(message));self.status.set(str(message))
        if typ=='progress':
            total=event.get('total');completed=event.get('completed') or 0
            self.last_completed=completed
            if total:self.last_total=total
            if total:
                self.progress.stop();self.progress.configure(mode='determinate',maximum=total,value=completed)
                self.status.set('%s of %s simulated' % (completed,total))
            else:
                if str(self.progress['mode']) != 'indeterminate':self.progress.configure(mode='indeterminate');self.progress.start(80)
                self.status.set('%s simulated · round %s' % (completed,event.get('generation',0)))
        if typ=='candidate':
            self._add_row(event['row'])
            if not self._history_line.get('saved'):self._history_save(final=False)
        if typ=='complete':
            self.progress.stop()
            rows=event.get('rows',[])
            for row in rows:self._add_row(row)
            counts=event.get('counts') or {key:sum(row.get('status')==key for row in rows) for key in ('completed','failed','rejected','cancelled')}
            processed=sum(counts.get(key,0) for key in ('completed','failed','rejected','cancelled'))
            state=event.get('status','Finished')
            maximum=max(1,processed) if state in ('completed','partial') else max(1,self.last_total or processed+1,processed)
            self.progress.configure(mode='determinate',maximum=maximum,value=processed)
            self.pareto_ids=list(event.get('pareto_ids',[]))
            self._refresh_results()
            from emx_campaign import failure_text
            reason=next(filter(None,map(failure_text,rows)),'')
            if reason:self.log_lines.append(reason)
            self.status.set('%s · %s%s completed, %s failed, %s rejected, %s cancelled · %s' % (state,(reason if len(reason)<=90 else reason[:89]+'…')+' · ' if reason else '',counts.get('completed',0),counts.get('failed',0),counts.get('rejected',0),counts.get('cancelled',0),event.get('output_dir') or ''))
            self.update_plot()
            self._history_line['status']=state;self._history_save()

    def _add_row(self,row):
        ident=str(row['id']);row=copy.deepcopy(row)
        existing=self.rows.get(ident);signature=self._snp_signature(row)
        state=self._hydrate_state.get(ident)
        if row.get('status')=='completed':
            row['metrics']=copy.deepcopy(existing.get('metrics',[])) if existing and state and state[0]==signature else []
            if existing and state and state[0]==signature:
                if existing.get('data_error'):row['data_error']=existing['data_error']
                if existing.get('_data_pending'):row['_data_pending']=True
                for key in ('objective_values','feasible','violation'):
                    if key in existing:row[key]=copy.deepcopy(existing[key])
        self.rows[ident]=row
        self._queue_hydration(ident,signature)
        # The frontier is computed over all completed, feasible candidates so far.
        from emx_search import pareto
        try:
            self.pareto_ids=[str(r['id']) for r in pareto(list(self.rows.values()))]
        except (TypeError, ValueError):
            self.pareto_ids=[]
        self._refresh_results()
        self._schedule_plot()

    @staticmethod
    def _snp_signature(row):
        path=row.get('snp_path')
        try:
            stat=os.stat(path);file_sig=(stat.st_dev,stat.st_ino,stat.st_size,getattr(stat,'st_mtime_ns',stat.st_mtime))
        except (OSError,TypeError):file_sig=None
        return (path,file_sig,json.dumps(row.get('network') or {},sort_keys=True),row.get('job_dir'))

    def _queue_hydration(self,ident,signature):
        row=self.rows[ident]
        if row.get('status')!='completed':return
        state=self._hydrate_state.get(ident)
        if state and state[0]==signature:return
        self._hydrate_serial+=1;serial=self._hydrate_serial
        self._hydrate_state[ident]=(signature,serial)
        row['metrics']=[];row['objective_values']=[];row['feasible']=None;row['violation']=None;row.pop('data_error',None);row.pop('evaluation_error',None);row['_data_pending']=True
        config=getattr(self.campaign,'config',None) or {}
        specs=metric_specs(config.get('objectives') or [],config.get('constraints') or [])
        self._hydrate_tasks.put((self._result_revision,ident,serial,signature,copy.deepcopy(row),specs))

    def _drain_hydrated(self):
        changed=False
        while True:
            try:revision,ident,serial,signature,row=self._hydrate_done.get_nowait()
            except queue.Empty:break
            if revision!=self._result_revision or self._hydrate_state.get(ident)!=(signature,serial) or ident not in self.rows:continue
            if self._snp_signature(self.rows[ident])!=signature:
                self._queue_hydration(ident,self._snp_signature(self.rows[ident]));continue
            self.rows[ident]['metrics']=row.get('metrics',[]);self.rows[ident].pop('_data_pending',None)
            if row.get('data_error'):self.rows[ident]['data_error']=row['data_error'];self.log_lines.append('%s: %s' % (ident,row['data_error']))
            else:
                self.rows[ident].pop('data_error',None)
                config=getattr(self.campaign,'config',{}) or {}
                if config.get('objectives') or config.get('constraints'):
                    from emx_search import evaluate_response
                    try:self.rows[ident].update(evaluate_response(row['metrics'],config.get('objectives',[]),config.get('constraints',[])))
                    except (ValueError,TypeError,KeyError) as exc:
                        self.rows[ident]['evaluation_error']='Objective evaluation failed: %s' % exc;self.log_lines.append('%s: %s' % (ident,self.rows[ident]['evaluation_error']))
                else:self.rows[ident].update(feasible=True,violation=0.0)
            changed=True
        if changed:
            from emx_search import pareto
            try:self.pareto_ids=[str(r['id']) for r in pareto(list(self.rows.values()))]
            except (TypeError,ValueError):self.pareto_ids=[]
            self._refresh_results();self._schedule_plot();self._result_buttons_update();self._first_chart()
            if not self.is_running and not any(r.get('_data_pending') for r in self.rows.values()):self._history_save()
            if getattr(self,'_loaded_note','') and self.status.get().startswith(self._loaded_note) and not any(r.get('_data_pending') for r in self.rows.values()):
                self.status.set(self._loaded_note)

    def _sample_value(self, row, metric):
        try: frequency=float(self.sample_frequency.get())
        except ValueError: return None
        for sample in row.get('metrics') or []:
            if sample.get('frequency_hz') == frequency:
                value=sample.get(metric)
                if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value): return value
        return None

    def _configure_result_columns(self,keys):
        """(Re)build result columns: fixed metrics plus one per pin-assigned key."""
        keys=tuple(keys)
        if keys==self._pin_keys:return
        self._pin_keys=keys
        # Display columns may name keys that are about to disappear.
        self.results.configure(displaycolumns='#all')
        srf=tuple(SRF_KEYS.values())
        self.results.configure(columns=('status','values','objectives','constraint','snp')+METRICS+srf+keys)
        self.results.heading('#0',text='Result',anchor='w');self.results.column('#0',width=70,stretch=False)
        for name,title,width in [('status','Status',150),('values','Parameters',260),('objectives','Goal values',140),('constraint','Limits met',85),('snp','SNP file',160)]:
            self.results.heading(name,text=title,anchor='w');self.results.column(name,width=width,minwidth=65,stretch=name=='values')
        for metric in METRICS+srf+keys:
            self.results.heading(metric,text=metric+(' (GHz)' if metric in srf else _metric_unit(metric)),anchor='e',command=lambda m=metric:self._sort_results(m))
            self.results.column(metric,width=95 if metric in srf else 85 if metric in METRICS else max(110,7*len(metric)+40),minwidth=65,stretch=False,anchor='e')
        if self.sort_column and self.sort_column not in METRICS+srf+keys:self.sort_column=None;self.sort_reverse=False

    def _pin_metric_keys(self):
        """Pin-assigned metric keys of the active configuration, then any observed."""
        _,config=self._chart_context()
        keys=[spec['key'] for spec in metric_specs(config.get('objectives') or [],config.get('constraints') or [])]
        for row in self.rows.values():
            for sample in row.get('metrics') or []:
                keys.extend(k for k in sample if isinstance(k,str) and '[' in k)
        return tuple(dict.fromkeys(keys))

    def _update_display_columns(self):
        # Prefer the campaign's frozen source when results belong to a run.
        campaign_source=getattr(self.campaign,'source',None) if self.rows else None
        source=campaign_source or self.source or {}
        keys=self._pin_metric_keys();self._configure_result_columns(keys);config=self._chart_context()[1]
        declared=(source.get('definition') or {}).get('emx_metrics') or []
        metrics=[m for m in METRICS if m in declared]
        if not metrics or source.get('custom_pins'):
            # Custom leg pins have no default winding pairs: show only measured plain metrics.
            observed={m for row in self.rows.values() for sample in row.get('metrics') or [] for m in METRICS if m in sample}
            metrics=[m for m in METRICS if m in observed]
        if not metrics and not keys: metrics=list(METRICS)
        srf=tuple(SRF_KEYS[m] for m in metrics if m in SRF_KEYS)
        self.results.configure(displaycolumns=('status',)+tuple(metrics)+srf+keys+('values',)+(('objectives',) if config.get('objectives') else ())+(('constraint',) if config.get('constraints') else ()))

    def _show_legend(self):
        """Only colours that can occur: without goals and limits there is nothing to meet."""
        config=self._chart_context()[1];limits=bool(config.get('constraints'));goals=bool(config.get('objectives'))
        for chip in self.legend_chips.values():chip.pack_forget()
        for state,shown in (('optimal',goals),('feasible',limits),('infeasible',limits),('fail',(goals or limits) and any(row.get('status') in ('failed','rejected','cancelled') for row in self.rows.values()))):
            if shown:self.legend_chips[state].pack(side='left',padx=(0,4))
        background,foreground=ROW_COLORS['feasible' if limits else 'pending'];self.results.tag_configure('feasible',background=background,foreground=foreground)

    def _refresh_results(self):
        self._update_display_columns();self._show_legend()
        frequencies=sorted({float(s['frequency_hz']) for r in self.rows.values() for s in r.get('metrics') or []
                            if isinstance(s.get('frequency_hz'),(int,float)) and not isinstance(s.get('frequency_hz'),bool) and math.isfinite(s['frequency_hz'])})
        labels=[repr(f) for f in frequencies]
        self.frequency_combo.configure(values=labels)
        if self.sample_frequency.get() not in labels: self.sample_frequency.set(labels[0] if labels else '')
        from emx_campaign import failure_text
        self.results.column('status',width=330 if any(failure_text(row) or rule_conflicts(row) for row in self.rows.values()) else 150)
        for ident,row in self.rows.items():
            values=row.get('values') or {}; text=',  '.join('%s %s' % (str(k).replace('_',' '),'auto' if v is None else '%.6g' % v if isinstance(v,float) else v) for k,v in values.items())
            warnings=row.get('warnings') or []
            reason=failure_text(row)
            broken=rule_conflicts(row)
            status='breaks PDK rule: %s%s' % (broken[0],' (+%d more)' % (len(broken)-1) if len(broken)>1 else '') if broken and not reason and row.get('status')=='completed' else row.get('status','') + (': '+reason if reason else ' (%s warnings)' % len(warnings) if warnings else '')
            if row.get('data_error'):status+=' · no S-parameters'
            elif row.get('evaluation_error'):status+=' · goal not computed'
            elif row.get('_data_pending'):status+=' · reading'
            feasible=row.get('feasible')
            if row.get('status') in ('failed','rejected','cancelled'): state='fail'
            elif row.get('status') == 'completed' and feasible is False: state='infeasible'
            elif row.get('status') == 'completed' and feasible is True: state='optimal' if ident in self.pareto_ids else 'feasible'
            else: state='pending'
            metrics=[self._sample_value(row,m) for m in METRICS+self._pin_keys]
            cells=['%.7g' % v if v is not None else '—' for v in metrics]
            resonance=self_resonance(row.get('metrics'))
            cells[len(METRICS):len(METRICS)]=[srf_text(resonance.get(name)) for name in SRF_KEYS.values()]
            vals=(status,text,', '.join(map(str,row.get('objective_values') or [])), 'Yes' if row.get('status') == 'completed' and feasible is True else 'No' if row.get('status') == 'completed' and feasible is False else '—',row.get('snp_path') or '') + tuple(cells)
            tags=(state,'warning') if warnings else (state,)
            if self.results.exists(ident): self.results.item(ident,values=vals,tags=tags)
            else: self.results.insert('','end',iid=ident,text=ident,values=vals,tags=tags)
        self._apply_sort();self._update_empty_text()

    def _sort_results(self, metric):
        self.sort_reverse = not self.sort_reverse if self.sort_column == metric else False
        self.sort_column=metric;self._apply_sort()

    def _apply_sort(self):
        if not self.sort_column: return
        present=[];missing=[]
        for ident in self.results.get_children():
            if self.sort_column in SRF_KEYS.values():
                entry=self_resonance(self.rows[ident].get('metrics')).get(self.sort_column)
                value=None if entry is None else (('below','at','above').index(entry[0]),entry[1])
            else:value=self._sample_value(self.rows[ident],self.sort_column)
            (missing if value is None else present).append((ident,value))
        present.sort(key=lambda item:item[1],reverse=self.sort_reverse)
        for index,(ident,_) in enumerate(present+missing): self.results.move(ident,'',index)

    def _chart_context(self):
        campaign_config=getattr(self.campaign,'config',None)
        if campaign_config:
            return (getattr(self.campaign,'source',None) or self.source or {},campaign_config)
        try: goals=self._parse_goals(self.objectives.get('1.0','end'),strict=False)
        except ValueError: goals=[]
        try: limits=self._parse_goals(self.constraints.get('1.0','end'),True,strict=False)
        except ValueError: limits=[]
        try: frequencies=solver_frequencies(lambda k:self.v[k].get(),self._active_solver)
        except ValueError: frequencies=[]
        return self.source or {},dict(mode='optimize' if self.mode.get()=='optimize' else 'sweep',axes=[] if self.mode.get()=='single' else list(self.axes.values()),objectives=goals,constraints=limits,emx=dict(frequencies_hz=frequencies))

    def _refresh_chart_choices(self):
        from emx_charts import axis_options
        source,config=self._chart_context()
        try: options=axis_options(source,config,list(self.rows.values()))
        except (ValueError,KeyError,TypeError): return
        params=options.get('parameters',[]);metrics=options.get('metrics',[])
        objectives=options.get('objectives',[])
        mode=config.get('mode','sweep')
        frequencies=[str(f) for f in options.get('frequencies_hz',[])]
        choices=dict(x=list(metrics if mode=='optimize' else params)+[FREQUENCY],y=metrics,grid_y=params,slice=params,z=metrics,x_frequency_hz=frequencies,y_frequency_hz=frequencies,z_frequency_hz=frequencies)
        for key,index in (('grid_y',1),('slice',2)):
            if params and self.chart_vars[key].get() not in params:self.chart_vars[key].set(params[min(index,len(params)-1)])
        if mode == 'optimize' and objectives:
            for key,index in (('x',0),('y',1),('z',2)):
                if not self.chart_vars[key].get() and len(objectives)>index:
                    self.chart_vars[key].set(metric_key(objectives[index]))
                    self.chart_vars[key+'_frequency_hz'].set(str(objectives[index].get('frequency_hz','')))
        axis=self.chart_vars['slice'].get()
        dimension=next((d for d in options.get('dimensions',[]) if axis in d.get('names',[])),{})
        choices['slice_value']=[str(v) for v in dimension.get('values',[])]
        three_sweep=mode=='sweep' and len(options.get('dimensions',[]))==3
        three_opt=mode=='optimize' and len(objectives)==3
        enabled=dict(x=True,y=True,x_frequency_hz=mode=='optimize',y_frequency_hz=True,grid_y=mode=='sweep' and len(options.get('dimensions',[])) in (2,3),slice=three_sweep,slice_value=three_sweep,z=three_opt,z_frequency_hz=three_opt)
        current=self.chart_vars['x'].get()
        if current not in choices['x'] or current==FREQUENCY and self._x_by_default and len(choices['x'])>1:
            # parameters or goals first; frequency by itself only while there is nothing else
            current=choices['x'][0];self.chart_vars['x'].set(current);self._x_by_default=current==FREQUENCY
        if current==FREQUENCY:     # every frequency is on the axis
            enabled={key:key in ('x','y') for key in enabled}
        self.pairs_button.configure(state='normal' if mode=='optimize' else 'disabled')
        self.pairs_button.pack(side='left',padx=(0,4),after=self.chart_toolbar_buttons[2]) if mode=='optimize' else self.pairs_button.pack_forget()
        for key,values in choices.items():
            self.chart_combos[key].configure(values=values,state='readonly' if enabled[key] else 'disabled')
            self._show_chart_cell(key,enabled[key])
            if self.chart_vars[key].get() not in values:self.chart_vars[key].set(values[0] if values else '')
        self._size_chart_cells()
        if mode=='sweep':
            dimensions=options.get('dimensions',[]);x=self.chart_vars['x'].get()
            xdim=next((d for d in dimensions if x in d.get('names',[])),None)
            grid=self.chart_vars['grid_y'].get()
            if xdim and grid in xdim.get('names',[]):
                other=next((d['names'][0] for d in dimensions if d is not xdim and d.get('names')),None)
                if other:self.chart_vars['grid_y'].set(other)
            if len(dimensions)==3:
                grid=self.chart_vars['grid_y'].get()
                remaining=next((d for d in dimensions if x not in d.get('names',[]) and grid not in d.get('names',[])),None)
                if remaining and self.chart_vars['slice'].get() not in remaining['names']:
                    self.chart_vars['slice'].set(remaining['names'][0])
                    values=[str(v) for v in remaining.get('values',[])]
                    self.chart_combos['slice_value'].configure(values=values)
                    if self.chart_vars['slice_value'].get() not in values:self.chart_vars['slice_value'].set(values[0] if values else '')

    def _editor_spec(self):
        source,config=self._chart_context();spec=dict(mode=config.get('mode','sweep'))
        if self.chart_vars['x'].get()==FREQUENCY:
            if not self.chart_vars['y'].get():raise ValueError('Choose what to plot over frequency.')
            spec.update(x=FREQUENCY,y=self.chart_vars['y'].get());return spec
        for key,var in self.chart_vars.items():
            value=var.get()
            if key.endswith('_frequency_hz'):
                if value:
                    try:value=float(value)
                    except ValueError:raise ValueError('Frequency must be numeric.')
                else:value=None
            spec[key]=value
        from emx_charts import axis_options
        options=axis_options(source,config,list(self.rows.values()))
        dimension=next((d for d in options['dimensions'] if spec.get('slice') in d['names']),{})
        spec['slice_value']=next((v for v in dimension.get('values',[]) if str(v)==spec['slice_value']),spec['slice_value'])
        if not spec['x'] or not spec['y']:raise ValueError('Choose X and Y before adding or updating a chart.')
        return spec

    def _toggle_manager(self):
        if self.manager_open.get():self.chart_editor.grid()
        else:self.chart_editor.grid_remove()

    def _current_page(self):
        tab=self.chart_notebook.select()
        return next((page for page in self.chart_pages if str(page)==tab),None)

    def _current_chart(self):
        page=self._current_page()
        return page.active if page else None

    def _page_for(self,new_page):
        """The page a chart goes to: the one in front (else the last one), or a new one."""
        page=None if new_page else self._current_page() or (self.chart_pages[-1] if self.chart_pages else None)
        if page is None:
            page=ChartPage(self.chart_notebook);self.chart_pages.append(page);self.chart_notebook.add(page,text='Charts')
            if self.only_fit.get():
                self._pre_fit_tab_states[str(page)]='normal';self.chart_notebook.tab(page,state='hidden')
        return page

    def _new_chart(self,spec,new_page=False):
        self._chart_counter+=1
        page=self._page_for(new_page)
        frame=tk.Frame(page.body,bg=fw.PANEL,highlightthickness=1,highlightbackground=LINE,highlightcolor=LINE)
        frame.columnconfigure(0,weight=1);frame.rowconfigure(1,weight=1)
        bar=ttk.Frame(frame,padding=(6,1,2,0));bar.grid(row=0,column=0,sticky='ew')
        spec=copy.deepcopy(spec);spec.pop('new_page',None)
        visible=tk.BooleanVar(value=spec.get('legend_visible',True))
        plot=Plot(frame,self.select_row);plot.configure(width=1,height=1,highlightthickness=0);plot.grid(row=1,column=0,sticky='nsew')
        chart=dict(page=page,frame=frame,plot=plot,visible=visible,spec=spec,legend_ids=[],legend_keys=[],legend_labels=[],legend_useful=False,
                   number=self._chart_counter,title=tk.StringVar(value=''),notes=tk.StringVar(value=''))
        def mark(index):
            if index<len(chart['legend_ids']) and chart['legend_ids'][index]:self.select_row(chart['legend_ids'][index][0])
        chart['legend'],chart['listing']=page.make_listing(lambda index:self._toggle_curve(chart,index),mark)
        def toggle():
            chart['spec']['legend_visible']=visible.get()
            page.refresh_legend()
        def refresh_legend():
            """One curve or a colour map needs no legend."""
            chart['legend_useful']=len(chart['legend_ids'])>1 or (chart['spec'].get('x')==FREQUENCY and bool(chart['legend_ids']))
            check.pack(side='right',padx=(6,0),after=close) if chart['legend_useful'] else check.pack_forget()
            page.refresh_legend()
        chart['refresh_legend']=refresh_legend;chart['show_all']=lambda shown:self._show_curves(chart,shown)
        close=ttk.Button(bar,text='×',style='Link.TButton',command=lambda:self.delete_chart(chart));close.pack(side='right',padx=(6,2))
        ui_kit.Tooltip(close,'Remove this chart.  The results stay.')
        check=ttk.Checkbutton(bar,text='Legend',variable=visible,command=toggle)
        title=ttk.Label(bar,textvariable=chart['title'],style='Section.TLabel');title.pack(side='left')
        readout=ttk.Label(bar,textvariable=plot.readout,style='Muted.TLabel',width=1);readout.pack(side='left',fill='x',expand=True,padx=8)
        notes=ttk.Label(frame,textvariable=chart['notes'],style='Muted.TLabel');notes.grid(row=2,column=0,sticky='w',padx=6);notes.grid_remove()
        chart['notes'].trace_add('write',lambda *_:notes.grid() if chart['notes'].get() else notes.grid_remove())
        frame.bind('<Configure>',lambda event:notes.configure(wraplength=max(120,event.width-14)),add='+')
        for widget in (plot,bar,title,readout):widget.bind('<ButtonPress-1>',lambda event:self._activate(chart),add='+')
        self.charts.append(chart);page.add(chart);self.chart_notebook.select(page)
        self._sync_chart_selection()
        if not self._fit_after:self._fit_after=self.after_idle(self._fit_chart_pane)
        return chart

    def _fit_chart_pane(self):
        """A second row of tiles takes height from the table, as long as the table keeps a few rows."""
        self._fit_after=None;page=self._current_page()
        if not page or len(page.charts)<=grid_columns(len(page.charts)):return
        self.update_idletasks()
        rows=(len(page.charts)+grid_columns(len(page.charts))-1)//grid_columns(len(page.charts))
        missing=rows*MIN_TILE_HEIGHT-page.canvas.winfo_height()
        position=self.results_pane.sashpos(0);wanted=min(position+missing,self.results_pane.winfo_height()-TABLE_MIN_HEIGHT)
        if wanted>position:self.results_pane.sashpos(0,wanted)

    def _activate(self,chart):
        """A click in a tile makes it the chart Edit, Remove, Export and the legend act on."""
        if chart not in self.charts or chart['page'].active is chart:return
        chart['page'].select(chart);self._chart_selected()

    def _toggle_curve(self,chart,index):
        if index>=len(chart['legend_keys']):return
        hidden=set(chart['spec'].get('hidden') or []);hidden^={chart['legend_keys'][index]}
        chart['spec']['hidden']=sorted(hidden);self._activate(chart);self.update_plot()

    def _show_curves(self,chart,shown):
        chart['spec']['hidden']=[] if shown else sorted(set(chart['legend_keys']));self.update_plot()

    def add_chart(self):
        try:
            self._refresh_chart_choices();spec=self._editor_spec()
            from emx_charts import build_chart
            source,config=self._chart_context();build_chart(spec,source,config,list(self.rows.values()),self.pareto_ids)
            self._new_chart(spec,self.placement.get()=='new');self.update_plot()
        except (ValueError,KeyError,TypeError) as exc:messagebox.showerror('Chart',str(exc),parent=self)

    def update_chart(self):
        chart=self._current_chart()
        if not chart:return
        try:
            spec=self._editor_spec()
            from emx_charts import build_chart
            source,config=self._chart_context();build_chart(spec,source,config,list(self.rows.values()),self.pareto_ids)
            spec['legend_visible']=chart['visible'].get();chart['spec']=spec;self._sync_chart_selection();self.update_plot()
        except (ValueError,KeyError,TypeError) as exc:messagebox.showerror('Chart',str(exc),parent=self)

    def delete_chart(self,chart=None):
        chart=chart or self._current_chart()
        if not chart:return
        page=chart['page'];self.charts.remove(chart);page.remove(chart)
        if not page.charts:self._drop_page(page)
        self._sync_chart_selection()

    def _drop_page(self,page):
        self.chart_pages.remove(page);self._pre_fit_tab_states.pop(str(page),None);self.chart_notebook.forget(page);page.destroy()

    def _drop_foreign_charts(self,config):
        """New results: charts of the other run type go; without any chart left the first one is made again."""
        from emx_charts import fits_mode
        for chart in list(self.charts):
            if not fits_mode(chart['spec'],config.get('mode','sweep')):self.delete_chart(chart)

    def _clear_charts(self):
        for page in list(self.chart_pages):self._drop_page(page)
        self.charts=[];self._sync_chart_selection()

    def add_all_pairs(self):
        from itertools import combinations
        from emx_charts import axis_options,build_chart
        source,config=self._chart_context()
        options=axis_options(source,config,list(self.rows.values()))
        goals=options.get('objectives',[]);metrics=options.get('metrics',[])
        frequencies=options.get('frequencies_hz',[])
        if config.get('mode')!='optimize' or not goals or not frequencies:
            messagebox.showerror('Chart','Optimization, a goal and a frequency are required.',parent=self);return
        goal_axes=list(dict.fromkeys((metric_key(g),g.get('frequency_hz')) for g in goals))
        if len(goal_axes)>=2: axes=goal_axes
        else:
            try: frequency=float(self.chart_vars['y_frequency_hz'].get())
            except ValueError:frequency=frequencies[0]
            axes=[(metric,frequency) for metric in metrics]
        if len(axes)<2:
            messagebox.showerror('Chart','At least two metric and frequency axes are required.',parent=self);return
        new_page=self.placement.get()=='new'         # the pairs share one new page
        for x,y in combinations(axes,2):
            spec=dict(mode='optimize',x=x[0],y=y[0],x_frequency_hz=x[1],y_frequency_hz=y[1])
            if len(goals)==3:
                color=next((axis for axis in axes if axis not in (x,y)),None)
                if color is None:continue
                spec.update(color=color[0],color_frequency_hz=color[1])
            try:build_chart(spec,source,config,list(self.rows.values()),self.pareto_ids)
            except ValueError:continue
            self._new_chart(spec,new_page);new_page=False
        self.update_plot()

    def _sync_chart_selection(self):
        """Tile and tab titles say what each chart shows."""
        def axis(spec,key):
            name=spec.get(key,'');frequency=spec.get(key+'_frequency_hz')
            if spec.get('mode')=='optimize' and frequency is not None:return '%s @ %s' % (name,_ghz_text(frequency))
            return self._field_text(name)
        short=lambda text,size:text if len(text)<=size else text[:size-1]+'…'
        for chart in self.charts:
            chart['title'].set(short('%s  vs  %s' % (axis(chart['spec'],'y'),axis(chart['spec'],'x')),40))
        for number,page in enumerate(self.chart_pages,1):
            title=page.charts[0]['title'].get() if len(page.charts)==1 else 'Page %d · %d charts' % (number,len(page.charts))
            self.chart_notebook.tab(page,text=short(title,34))
        if hasattr(self,'edit_button'):self.edit_button.configure(state='normal' if self._current_chart() else 'disabled')
        if hasattr(self,'empty_label'):self._update_empty_text()

    def _chart_selected(self,event=None):
        self._sync_chart_selection()
        chart=self._current_chart()
        if chart:
            def load():
                for key,var in self.chart_vars.items():
                    value=chart['spec'].get(key, chart['spec'].get({'z':'color','z_frequency_hz':'color_frequency_hz'}.get(key,'')))
                    if value is None and key not in chart['spec']:continue
                    var.set(str(value) if key=='slice_value' and key in chart['spec'] else '' if value is None else str(value))
            load();self._refresh_chart_choices();load();self._refresh_chart_choices()

    def reset_chart(self):
        chart=self._current_chart()
        if chart:chart['plot'].reset()

    def _selection_changed(self):
        selected=self.results.selection();ident=selected[0] if selected else None
        if ident in self.rows:self._queue_hydration(ident,self._snp_signature(self.rows[ident]))
        self._result_buttons_update()
        for chart in self.charts:
            chart['plot'].highlight=ident;chart['plot'].draw();chart['listing'].selection_clear(0,'end')
            for index,ids in enumerate(chart['legend_ids']):
                if ident and ident in ids:chart['listing'].selection_set(index);chart['listing'].see(index);break

    @staticmethod
    def _fit_frequency_count(row):
        values=set()
        for sample in (row or {}).get('metrics') or []:
            frequency=sample.get('reported_frequency_hz',sample.get('frequency_hz'))
            if isinstance(frequency,(int,float)) and not isinstance(frequency,bool) and math.isfinite(frequency) and frequency>0:values.add(frequency)
        return len(values)

    def _result_buttons_update(self):
        selected=self.results.selection()
        row=self.rows.get(selected[0]) if selected else None
        eligible=bool(row and row.get('status')=='completed' and row.get('snp_path') and Path(row['snp_path']).is_file() and not row.get('data_error') and not row.get('_data_pending') and getattr(self.campaign,'source',None) and not self.campaign.source.get('offline'))
        identity=(row or {}).get('source') or {}
        fit_ready=eligible and self._fit_frequency_count(row)>=2
        if row:
            broken=rule_conflicts(row)
            self.result_target.set(('Below the PDK rules, still ranked with the others: %s\n' % ' '.join(broken) if broken else '')+'Result %s · layout %s / %s · SNP %s%s' % (row.get('id'),identity.get('library','?'),identity.get('cell','?'),row.get('snp_path') or 'unavailable',(' · '+row['data_error']) if row.get('data_error') else ''))
        else:self.result_target.set('Select a completed result in the table first.')
        if eligible and not fit_ready:self.result_target.set(self.result_target.get()+' · A schematic needs at least 2 distinct measured frequency points.')
        for index,button in enumerate(self.result_buttons):button.configure(state='normal' if eligible and (index!=1 or fit_ready) and not self._result_worker and not self._loading else 'disabled')
        if hasattr(self,'start_btn') and not self.is_running:self.start_btn.configure(state='disabled' if self._result_worker or self._loading else 'normal')
        self.load_results_btn.configure(state='disabled' if self._result_worker or self._loading or self.is_running else 'normal')
        self.result_cancel_button.configure(state='normal' if self._result_worker else 'disabled')
        if hasattr(self,'refresh_status'):
            self.result_cancel_button.pack(side='right',padx=(6,0)) if self._result_worker else self.result_cancel_button.pack_forget()
            self.refresh_status()

    def _video_ready(self):
        campaign = self.campaign
        return bool(campaign and not self.is_running and not self._loading and
                    not self._result_worker and self.rows and
                    getattr(campaign, 'output_dir', None) and
                    campaign.config.get('mode') == 'optimize')

    def _completed_count(self):
        return sum(1 for row in self.rows.values() if row.get('status') == 'completed')

    def _planned_count(self):
        campaign = self.campaign
        space = getattr(campaign, 'space', None)
        planned = len(self.rows)
        if space is not None:
            size = space.size
            optimizer = getattr(campaign, '_optimizer', None)
            if optimizer is not None:
                size = min(size, optimizer.population * optimizer.generations)
            planned = max(planned, size)
        return planned

    def _fmp_campaign_dir(self):
        directory = getattr(self.campaign, 'output_dir', None) if self.campaign else None
        if directory and (Path(directory) / 'campaign.json').is_file():
            return Path(directory)
        return None

    def _fmp_state(self):
        """(enabled, reason) for the Fit parametric model button."""
        problem = fmp_app_problem(fmp_app_path())
        if problem:
            return False, problem
        if self._loading:
            return False, ''
        if self._fmp_campaign_dir() is None or not self._completed_count():
            return False, 'Needs a campaign with at least one completed candidate'
        return True, ''

    def _update_fmp_button(self):
        enabled, reason = self._fmp_state()
        self.fmp_btn.configure(state='normal' if enabled else 'disabled')
        if self.fmp_note.get() != reason:
            self.fmp_note.set(reason)

    def _campaign_technology(self, directory):
        identity = (getattr(self.campaign, 'source', None) or {}).get('identity') or {}
        technology = identity.get('technology')
        if not technology:
            try:
                meta = json.loads((Path(directory) / 'campaign.json').read_text(encoding='utf-8'))
                technology = (meta.get('process') or {}).get('technology') or (meta.get('identity') or {}).get('technology')
            except (OSError, ValueError, AttributeError):
                technology = None
        return technology

    def fit_parametric_model(self):
        enabled, reason = self._fmp_state()
        if not enabled:
            if reason:
                messagebox.showinfo('Fit parametric model', reason, parent=self)
            return
        pins = leg_pin_ports(next((row.get('design') for row in self.rows.values() if row.get('status') == 'completed'), None))
        if pins:
            messagebox.showinfo('Fit parametric model', 'These results have leg pins (%s%s).  The model fitter takes coils with their own terminals only '
                '(L1, L2, tap, ground).\n\nOn the Layout page open Leg pins, choose Default for all, and run the sweep again; then fit that sweep.'
                % (', '.join(pins[:3]), ' …' if len(pins) > 3 else ''), parent=self)
            return
        directory = self._fmp_campaign_dir()
        completed = self._completed_count()
        planned = self._planned_count()
        if completed < FMP_FEW_POINTS or completed < planned or self.is_running:
            detail = '%s of %s planned candidates completed%s.' % (completed, planned, ' (campaign still running)' if self.is_running else '')
            if not messagebox.askokcancel('Fit parametric model',
                    'Few points, limited accuracy. ' + detail + ' Only completed candidates are used.\n\nContinue?', parent=self, icon='warning'):
                return
        app = fmp_app_path()
        try:
            process, log_path, argv = launch_fmp(app, directory, self._campaign_technology(directory))
        except Exception as exc:
            messagebox.showerror('Fit parametric model', 'Could not start the fitter:\n%s' % exc, parent=self)
            return
        self._fmp_processes.append(process)
        self.log_lines.append('Started parametric fit: %s (log %s)' % (' '.join(argv), log_path))
        self.status.set('Parametric fit started; log: %s' % log_path)
        self.after(FMP_EARLY_EXIT_MS, lambda: self._check_fmp(process, log_path))

    def _check_fmp(self, process, log_path):
        try:
            code = process.poll()
        except Exception:
            return
        if code is None:
            return
        if process in self._fmp_processes:
            self._fmp_processes.remove(process)
        if code != 0:
            try:
                tail = Path(log_path).read_text(encoding='utf-8', errors='replace').splitlines()[-12:]
            except OSError:
                tail = []
            messagebox.showerror('Fit parametric model',
                'The fitter exited with code %s.\nLog: %s\n\n%s' % (code, log_path, '\n'.join(tail)), parent=self)

    def _update_video_button(self):
        if hasattr(self, 'fmp_btn'):
            self._update_fmp_button()
        ready = self._video_ready()
        self.video_btn.configure(text='Cancel video export' if self._video_active else 'Export optimization video',
                                 state='normal' if self._video_active or ready else 'disabled')
        path = self._portable_video_path() if ready else None
        self.video_play_btn.configure(state='normal' if path and path.is_file() else 'disabled')

    def _portable_video_path(self):
        directory = getattr(self.campaign, 'output_dir', None)
        if directory:
            return Path(directory) / 'optimization-history.png'

    def play_video(self):
        path = self._portable_video_path()
        if path is None:
            return
        try:
            from video_player import VideoPlayer
            VideoPlayer(self, path)
        except (ImportError, OSError, RuntimeError, ValueError, tk.TclError) as exc:
            messagebox.showerror('Play Video', str(exc), parent=self)

    def export_video(self):
        if self._video_active:
            self._cancel_result_action()
            return
        if not self._video_ready():
            return
        try:
            fps = _number(self.video_fps.get(), 'Video FPS', integer=True)
            if not 1 <= fps <= 60:
                raise ValueError('Video FPS must be an integer from 1 to 60.')
        except ValueError as exc:
            messagebox.showerror('Export Video', str(exc), parent=self)
            return

        campaign = self.campaign
        revision, run_id = self._result_revision, campaign.run_id
        rows = [dict(row, metrics=[]) for row in self.rows.values()]
        source, config = campaign.source, campaign.config
        current = self.source or {}
        if (current.get('schema') == 'flux.emx.source.v1' and
                current.get('identity') == source.get('identity') and
                current.get('design', {}).get('model') == source.get('design', {}).get('model') and
                source.get('schema') != 'flux.emx.source.v1'):
            source = current
        directory = campaign.output_dir
        cancel = self._result_cancel = threading.Event()
        self._video_active = True
        self.status.set('Preparing optimization video…')

        def progress(message):
            try:
                self._video_progress.put_nowait(message)
            except queue.Full:
                pass

        def work():
            result = None
            error = None
            try:
                from optimization_video import export_optimization
                result = export_optimization(rows, source, config, directory, fps,
                                             cancel_event=cancel, progress=progress)
            except InterruptedError:
                result = {'cancelled': True}
            except Exception as exc:
                error = str(exc)
            self._result_queue.put((revision, run_id, None, 'export_video', result, error))

        self._result_worker = threading.Thread(target=work, daemon=True)
        self._result_worker.start()
        self._result_buttons_update()
        self._update_video_button()

    def use_in_passive(self):
        """Hand the selected result to the Passive_TOP page (the window sets ``use_candidate``)."""
        selected=self.results.selection()
        row=self.rows.get(selected[0]) if selected else None
        if row and row.get('status')=='completed' and self.use_candidate:self.use_candidate(copy.deepcopy(row))

    def _start_result_action(self,action):
        selected=self.results.selection()
        if not selected or self._result_worker or self._loading:return
        ident=selected[0]
        if ident not in self.rows:return
        self._queue_hydration(ident,self._snp_signature(self.rows[ident]))
        row=copy.deepcopy(self.rows.get(ident) or {})
        source=copy.deepcopy(getattr(self.campaign,'source',None))
        if not source or row.get('status')!='completed' or row.get('data_error') or row.get('_data_pending') or not row.get('snp_path') or not Path(row['snp_path']).is_file():
            self._result_buttons_update();return
        if action=='fit_schematic' and self._fit_frequency_count(row)<2:
            self._result_buttons_update();return
        revision=self._result_revision;run_id=getattr(self.campaign,'run_id',None)
        output=(getattr(self.campaign,'config',{}) or {}).get('output_dir')
        cancel=threading.Event();self._result_cancel=cancel
        self.log_lines.append('%s: candidate %s · %s' % (action,ident,row['snp_path']))
        self.status.set('%s: candidate %s' % (action,ident))
        def work():
            try:
                import flux_results
                fn=getattr(flux_results,action)
                kwargs=dict(output_dir=output)
                if action!='open_snpfit':kwargs['cancel_event']=cancel
                receipt=fn(row,source,**kwargs)
                self._result_queue.put((revision,run_id,ident,action,receipt,None))
            except Exception as exc:self._result_queue.put((revision,run_id,ident,action,None,str(exc)))
        self._result_worker=threading.Thread(target=work,daemon=True);self._result_worker.start();self._result_buttons_update()

    def _cancel_result_action(self):
        if self._result_cancel:
            self._result_cancel.set();self.status.set('Cancellation requested; waiting for result action.')
            self.log_lines.append('Cancellation requested for result action.')

    def _drain_result_action(self):
        try:revision,run_id,ident,action,receipt,error=self._result_queue.get_nowait()
        except queue.Empty:return
        if action == 'export_video':
            self._video_active = False
        self._result_worker=None;self._result_cancel=None;self._result_buttons_update()
        if revision!=self._result_revision or run_id!=getattr(self.campaign,'run_id',None):return
        if action == 'export_video':
            if error:
                self.status.set('Video export failed.')
                self.log_lines.append('Video export failed. ' + error)
                if not self._close_callback:
                    messagebox.showerror('Export Video', error, parent=self)
            elif receipt.get('cancelled'):
                self.status.set('Video export cancelled.')
            else:
                message = 'Video saved · {layouts} layouts · {missing_layouts} status frames · {fps} fps · {path}'.format(**receipt)
                self.log_lines.append(message)
                self.status.set(message)
        elif error:
            self.log_lines.append('%s candidate %s failed: %s' % (action,ident,error));self.status.set('Result action failed; see Campaign log.')
            messagebox.showerror('Result action',error,parent=self)
        else:
            receipt=receipt or {};self.log_lines.append('%s candidate %s: %s' % (action,ident,receipt))
            self.status.set('%s completed for candidate %s · %s' % (action,ident,receipt.get('log_path','')))
            if action=='fit_schematic' and receipt.get('comparison'):self._show_fit_comparison(ident,receipt)
        if self._close_callback and not self.is_running:
            callback=self._close_callback;self._close_callback=None;callback()
            return True

    def _toggle_fit_only(self):
        for page in self.chart_pages:
            key=str(page)
            if self.only_fit.get():
                if key not in self._pre_fit_tab_states:self._pre_fit_tab_states[key]=self.chart_notebook.tab(page,'state')
                self.chart_notebook.tab(page,state='hidden')
            else:self.chart_notebook.tab(page,state=self._pre_fit_tab_states.pop(key,'normal'))
        if self.only_fit.get() and self._fit_tabs:self.chart_notebook.select(self._fit_tabs[-1])
        self.only_fit_check.pack(side='right') if self._fit_tabs else self.only_fit_check.pack_forget()
        self._sync_chart_selection()

    def _clear_fit_tabs(self):
        for frame in self._fit_tabs:
            self.chart_notebook.forget(frame);frame.destroy()
        self._fit_tabs=[]

    def _show_fit_comparison(self,ident,receipt):
        comparison=receipt['comparison'];freq=comparison.get('frequency_hz') or []
        original=comparison.get('original') or {};fitted=comparison.get('fitted') or {}
        for metric in METRICS:
            if metric not in original or metric not in fitted:continue
            if len(original[metric])!=len(freq) or len(fitted[metric])!=len(freq):
                self.log_lines.append('Fit comparison %s omitted: frequency and value lengths differ.' % metric);continue
            frame=ttk.Frame(self.chart_notebook);frame.columnconfigure(0,weight=1);frame.rowconfigure(1,weight=1)
            bar=ttk.Frame(frame);bar.grid(row=0,column=0,sticky='ew')
            plot=Plot(frame,self.select_row);plot.grid(row=1,column=0,sticky='nsew')
            listing=tk.Listbox(frame,height=3,width=18,exportselection=False,bg=fw.PANEL,fg=INK,font=ui_kit.fonts(self)['small'],relief='flat',bd=0,highlightthickness=0);listing.grid(row=1,column=1,sticky='ns')
            curves=[]
            for index,(name,values) in enumerate((('Original SNP',original[metric]),('Fit',fitted[metric]))):
                points=[]
                for x,y in zip(freq,values):
                    if isinstance(x,(int,float)) and isinstance(y,(int,float)) and math.isfinite(x) and math.isfinite(y):points.append((x,y,str(ident),index,SERIES_COLORS[index]))
                curves.append((name,points));listing.insert('end',name);listing.itemconfigure('end',foreground=SERIES_COLORS[index])
            def redraw(p=plot,c=curves,m=metric):p.set_points([point for _,points in c for point in points],'Frequency (Hz)',m + (' (nH)' if m in ('L','Lp','Ls') else ''))
            def delete_curve(c=curves,l=listing,draw=redraw):
                selected=l.curselection()
                if selected:
                    idx=selected[0];c.pop(idx);l.delete(idx);draw()
            ttk.Button(bar,text='Delete selected curve',command=delete_curve).pack(side='left')
            ttk.Label(bar,text='Result %s · %s' % (ident,metric)).pack(side='left')
            self._fit_tabs.append(frame);self.chart_notebook.add(frame,text='Fit %s %s' % (ident,metric));redraw()
        if self._fit_tabs:self.chart_notebook.select(self._fit_tabs[-1])
        self._toggle_fit_only()

    def _schedule_plot(self):
        if self._plot_after is None:self._plot_after=self.after(100,self._flush_plot)

    def _flush_plot(self):
        self._plot_after=None;self.update_plot()

    def select_row(self,ident):
        ident=str(ident)
        if self.results.exists(ident):self.results.selection_set(ident);self.results.see(ident)

    def update_plot(self):
        from emx_charts import build_chart
        for ident in list(self.rows):self._queue_hydration(ident,self._snp_signature(self.rows[ident]))
        source,config=self._chart_context()
        for chart in self.charts:
            plot=chart['plot'];listing=chart['listing'];points=[];legend=[]
            try:data=build_chart(chart['spec'],source,config,list(self.rows.values()),self.pareto_ids)
            except (ValueError,KeyError,TypeError) as exc:
                chart['data']={};chart['legend_ids']=[];chart['legend_keys']=[];chart['legend_labels']=[];listing.delete(0,'end');chart['notes'].set(str(exc));chart['refresh_legend']()
                plot.chart_type='line';plot.surface_points=[];plot.triangles=[];plot.surface_axes=None;plot.color_values={};plot.color_range=None;plot.color_label=''
                plot.set_points([],'','');plot.readout.set(str(exc));continue
            chart['data']=data
            plot.surface_points=data.get('points',[]) if data.get('type')=='surface' else []
            plot.triangles=data.get('triangles',[]) if data.get('type')=='surface' else []
            plot.zlabel=data.get('z_label','')
            surface_axes=(data.get('x_label',''),data.get('y_label',''),plot.zlabel) if data.get('type')=='surface' else None
            if surface_axes != plot.surface_axes:
                plot.azimuth=-.7;plot.elevation=.5;plot.surface_zoom=1.;plot.manual_view=False
                plot.surface_axes=surface_axes
            if data.get('type')=='surface':
                plot.color_values={str(p['id']):p['z'] for p in plot.surface_points};plot.color_label=plot.zlabel
            series=data.get('series') or []
            if not series and data.get('points'):series=[dict(label='Measured',points=data['points'])]
            all_colors=[p.get('color') for series_item in series for p in series_item.get('points',[]) if isinstance(p.get('color'),(int,float)) and math.isfinite(p['color'])]
            lo=min(all_colors) if all_colors else 0;hi=max(all_colors) if all_colors else 1
            type_changed=plot.chart_type!=data.get('type','line')
            plot.x_grid=data.get('x_grid',[]);plot.y_grid=data.get('y_grid',[])
            plot.breaks=set();plot.chart_type=data.get('type','line');plot.top_margin=55 if plot.chart_type=='heatmap' else 28;plot.x_ticks=data.get('x_ticks') or [];plot.y_ticks=data.get('y_ticks') or [];plot.color_label=data.get('color_label') or '';plot.color_range=(lo,hi) if all_colors else None;plot.color_values=({str(p['id']):p['z'] for p in plot.surface_points} if plot.chart_type=='surface' else {str(p['id']):p['color'] for item in series for p in item.get('points',[]) if isinstance(p.get('color'),(int,float)) and math.isfinite(p['color'])});plot.color_label=plot.zlabel if plot.chart_type=='surface' else plot.color_label
            hidden=set(chart['spec'].get('hidden') or [])
            for index,item in enumerate(series):
                ids=[];color=SERIES_COLORS[index%len(SERIES_COLORS)]
                label=item.get('label','Series %s' % (index+1));key=str(item.get('key',label));shown=key not in hidden
                for point in item.get('points',[]):
                    ident=str(point['id']);ids.append(ident);shade=color
                    c=point.get('color')
                    if isinstance(c,(int,float)) and math.isfinite(c):
                        t=(c-lo)/(hi-lo) if hi!=lo else .5;shade=plot_theme.value_color(t)
                    if not shown:continue
                    if point.get('break_before'):plot.breaks.add(ident)
                    if point.get('gap_before'):plot.breaks.add((ident,point['x']))
                    points.append((point['x'],point['y'],ident,index,shade))
                legend.append((label,ids,color,key,shown))
            top=listing.yview()[0];listing.delete(0,'end');chart['legend_ids']=[];chart['legend_keys']=[];chart['legend_labels']=[]
            for label,ids,color,key,shown in legend:
                listing.insert('end',(SHOWN if shown else HIDDEN)+label);listing.itemconfigure('end',foreground=color if shown else MUTED)
                chart['legend_ids'].append(ids);chart['legend_keys'].append(key);chart['legend_labels'].append(label)
            listing.yview_moveto(top);chart['refresh_legend']()
            plot.markers=len(points)<=600
            plot.empty_text='All curves are hidden (see Curves)' if legend and not any(item[4] for item in legend) else 'No measured data'
            if plot.chart_type=='heatmap':
                if not plot.x_grid:plot.x_grid=sorted(set(p[0] for p in points))
                if not plot.y_grid:plot.y_grid=sorted(set(p[1] for p in points))
                def grid_ticks(grid):
                    values=sorted(set(grid));count=min(5,len(values));indices=sorted(set(round(i*(len(values)-1)/max(1,count-1)) for i in range(count)))
                    return [(values[i],'%.5g' % values[i]) for i in indices]
                if not plot.x_ticks:plot.x_ticks=grid_ticks(plot.x_grid)
                if not plot.y_ticks:plot.y_ticks=grid_ticks(plot.y_grid)
            plot.set_points(points,data.get('x_label',''),data.get('y_label',''))
            if type_changed:plot.reset()
            notes=data.get('notes') or [];conflicts=data.get('conflicts') or []
            chart['notes'].set(' · '.join(map(str,notes+conflicts)))
            plot.readout.set('')
        self._selection_changed()

    def _objective_label(self, index):
        config=getattr(self.campaign,'config',{}) or {}
        goals=config.get('objectives') or []
        if index < 0 or index >= len(goals):return 'Objective %s' % (index+1)
        goal=goals[index];metric=str(metric_key(goal) or 'Objective %s' % (index+1))
        unit=_metric_unit(metric)
        frequency=goal.get('frequency_hz')
        try:frequency='%.6g Hz' % float(frequency)
        except (TypeError,ValueError):frequency='? Hz'
        direction=goal.get('direction') or ''
        if direction == 'target':direction='target %s' % goal.get('target','?')
        return '%s%s · %s · %s' % (metric,unit,frequency,direction)

    def _popup(self,event):
        ident=self.results.identify_row(event.y)
        if not ident:return
        self.select_row(ident);row=self.rows.get(ident,{})
        paths=self.candidate_log_paths(row)
        index=self._menu_index
        for key in ('solver','flux','setup','stream','folder'):
            self.menu.entryconfigure(index[key],state='normal' if paths.get(key) else 'disabled')
        self.menu.entryconfigure(index['snp'],state='normal' if row.get('snp_path') else 'disabled')
        source=row.get('source') or {}
        self.menu.entryconfigure(index['layout'],state='normal' if all(source.get(k) for k in ('library','cell','view')) else 'disabled')
        self.menu.tk_popup(event.x_root,event.y_root)

    def candidate_log_paths(self,row):
        """Files of one candidate (a path may not exist yet while it runs): solver / stream logs under its logs/,
        the setup error log, the campaign's flux_run.log and the run folder."""
        directory=row.get('job_dir') or row.get('run_dir')
        campaign_dir=getattr(self.campaign,'output_dir',None) if self.campaign else None
        logs=os.path.join(directory,'logs') if directory else None
        paths=dict(folder=directory,
                   solver=os.path.join(logs,'solver.log') if logs else None,
                   stream=os.path.join(logs,'stream.log') if logs else None,
                   setup=row.get('setup_log_copy') or row.get('setup_log_path'),
                   flux=os.path.join(campaign_dir,'flux_run.log') if campaign_dir else None)
        if directory and not os.path.isdir(directory):
            paths['folder']=directory if os.path.isdir(os.path.dirname(directory)) else None
        if not paths['solver'] and row.get('log_path'):paths['solver']=row['log_path']       # older campaign: the recorded log
        elif logs and not os.path.isfile(paths['solver']) and row.get('log_path') and os.path.isfile(str(row['log_path'])):
            paths['solver']=row['log_path']          # a pre-logs/ campaign keeps its old log names
        return paths

    def view_candidate_log(self,kind):
        ids=self.results.selection()
        if not ids:return
        row=self.rows[ids[0]];path=self.candidate_log_paths(row).get(kind)
        if not path:
            messagebox.showinfo('Log','No %s log is recorded for candidate %s.'%(kind,ids[0]),parent=self);return
        titles=dict(solver='Solver log',flux='Flux run log',setup='Setup / error log',stream='strmout log')
        from log_viewer import LogViewer
        self.last_log_viewer=LogViewer(self,path,'%s - %s'%(titles[kind],ids[0]),focus=row.get('id') if kind=='flux' else None,
                                       follow=bool(self.is_running))
        return self.last_log_viewer

    def open_run_folder(self):
        ids=self.results.selection()
        if not ids:return
        path=self.candidate_log_paths(self.rows[ids[0]]).get('folder')
        if not path:
            messagebox.showinfo('Run folder','No run folder is recorded for candidate %s.'%ids[0],parent=self);return
        from log_viewer import show_folder
        self.last_folder_dialog=show_folder(self,path)
        return self.last_folder_dialog

    def candidate_details(self):
        ids=self.results.selection()
        if not ids:return
        row=self.rows[ids[0]];source=row.get('source') or {};design=row.get('design') or {}
        details=dict(candidate=row.get('id'),status=row.get('status'),
                     source={key:source.get(key) for key in ('library','cell','view','technology','workspace','cds_lib','library_path')},
                     parameters=design.get('parameters',{}),layers=design.get('layers',{}),structure=design.get('structure'),
                     warnings=row.get('warnings') or [],error=row.get('error'),errors=row.get('errors') or [],
                     metric_units={'frequency_hz':'Hz','L':'nH','Lp':'nH','Ls':'nH','Q':'dimensionless','Qp':'dimensionless','Qs':'dimensionless','k':'dimensionless'},
                     self_resonance={name:srf_text(entry)+' GHz' for name,entry in self_resonance(row.get('metrics')).items()},
                     metrics=row.get('metrics') or [])
        self._log_window('Result '+str(ids[0]),json.dumps(details,ensure_ascii=False,indent=2,default=str),readonly=True)

    def open_candidate_log(self):
        selection=self.results.selection()
        if not selection:return
        path=self.rows[selection[0]].get('log_path')
        try:
            with open(path,'r',encoding='utf-8',errors='replace') as file:content=file.read()
            self._log_window('EMX log · '+path,content)
        except Exception as exc:messagebox.showerror('Cannot open log',str(exc),parent=self)

    open_export=None                 # set by the main window

    def shared_files(self):
        """Process file, layer map and EMX program chosen by hand in the EM settings, for the Passive_TOP page; what was
        found automatically is found again by the run."""
        if getattr(self,'_active_solver','emx')!='emx':return {}
        values={key:self.v[key].get().strip() for key in ('process_file','layer_map','emx_executable') if key in self.v}
        return {key:value for key,value in values.items() if value and value!=self._auto_paths.get(key)}

    def copy_snp(self):
        ids=self.results.selection()
        if ids:
            self.clipboard_clear();self.clipboard_append(self.rows[ids[0]].get('snp_path') or '')

    def copy_layout_identity(self):
        ids=self.results.selection()
        if ids:
            source=self.rows[ids[0]].get('source') or {}
            value='/'.join(str(source.get(k,'')) for k in ('library','cell','view'))
            self.clipboard_clear();self.clipboard_append(value)

    def show_log(self):self._log_window('Campaign log','\n'.join(self.log_lines))

    def _log_window(self,title,content,readonly=False):
        window,body=ui_kit.window(self,title);body.rowconfigure(0,weight=1);body.columnconfigure(0,weight=1)
        text=ui_kit.text_box(body,wrap='none',width=110,height=28);text.grid(row=0,column=0,sticky='nsew');text.insert('1.0',content)
        if readonly:text.configure(state='disabled')
        scroll=ttk.Scrollbar(body,command=text.yview);scroll.grid(row=0,column=1,sticky='ns');text.configure(yscrollcommand=scroll.set)
        ttk.Button(body,text='Save as…',command=lambda:self._save_text(text.get('1.0','end-1c'))).grid(row=1,column=0,sticky='e',pady=(10,0))
        ui_kit.show(window,self)

    def _save_text(self,content):
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.log')
        if path:
            with open(path,'w',encoding='utf-8') as file:file.write(content)

    def export_csv(self):
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.csv',filetypes=[('CSV','*.csv')])
        if not path:return
        with open(path,'w',encoding='utf-8',newline='') as file:
            writer=csv.writer(file)
            chart=self._current_chart()
            if chart:
                data=chart.get('data') or {};spec=chart['spec']
                writer.writerow(['candidate','x_label','x','y_label','y','z_label','z','color_metric','color_value','series','slice_axis','slice_value'])
                export_series=data.get('series') or ([dict(label='Measured',points=data.get('points',[]))] if data.get('points') else [])
                for item in export_series:
                    for point in item.get('points',[]):
                        writer.writerow([point.get('id'),data.get('x_label'),point.get('x'),data.get('y_label'),point.get('y'),data.get('z_label'),point.get('z'),data.get('color_label'),point.get('color'),item.get('label'),spec.get('slice',''),spec.get('slice_value','')])

    def choose_output(self):
        path=filedialog.askdirectory(parent=self)
        if path:self.v['output'].set(path)

    def save_settings(self):
        if not self.source:messagebox.showerror('Save settings','Draw a valid layout first.',parent=self);return
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.json',filetypes=[('JSON','*.json')])
        if not path:return
        values={k:v.get() for k,v in self.v.items()}
        self._store[self._active_solver]=self._capture()
        for key,auto in self._auto_paths.items():
            if values[key].strip()==auto:values[key]=''
        data=dict(schema='flux.emx.ui.settings.v1',model=self.source['design']['model'],output_is_auto=bool(self.auto_output and self.v['output'].get().strip()==self.auto_output),values=values,axes=list(self.axes.values()),mode=self.mode.get(),objectives=self.objectives.get('1.0','end-1c'),constraints=self.constraints.get('1.0','end-1c'),optimizer={k:v.get() for k,v in self.opt.items()},three_d=self.three_d.get(),cleanup=self.cleanup.get(),solver=self._active_solver,solver_store=copy.deepcopy(self._store),equal_current=self.equal_current.get(),run_mode=self.run_mode.get(),charts=self._chart_specs())
        try:
            with open(path,'x',encoding='utf-8') as file:json.dump(data,file,indent=2,allow_nan=False)
        except FileExistsError:messagebox.showerror('Save settings','Choose a new file to avoid overwriting existing settings.',parent=self)
        except Exception as exc:messagebox.showerror('Save settings',str(exc),parent=self)

    def load_settings(self):
        if not self.source:messagebox.showerror('Load settings','Draw a valid layout first.',parent=self);return
        path=filedialog.askopenfilename(parent=self,filetypes=[('JSON','*.json')])
        if not path:return
        try:
            with open(path,'r',encoding='utf-8') as file:data=json.load(file)
            if data.get('schema')!='flux.emx.ui.settings.v1' or data.get('model')!=self.source['design']['model']:raise ValueError('These settings belong to another device model.')
            from emx_search import SearchSpace
            axes=data.get('axes',[]);SearchSpace(self.source['fields'],axes)
            self._discovery_generation+=1
            self._discovery_request=None
            saved_solver=data.get('solver','emx')
            if saved_solver not in em_solver.solvers():raise ValueError('Unknown solver in settings.')
            if data.get('run_mode','local') not in em_solver.run_modes():raise ValueError('Unknown run mode in settings.')
            values=data.get('values') or {}
            # Older files keep tech file, key and conditions only in ``values``: they belong to the profile then in use.
            owner=saved_solver if saved_solver!='emx' else next((n for n in em_solver.profiles() if n+'_executable' in values),None)
            for name,stored in (data.get('solver_store') or {}).items():
                if name in self._store and isinstance(stored,dict):
                    kept={key:values[key] for key in PROFILE_KEYS if name==owner and key in values}
                    self._store[name]=dict(self._store[name] or {},**dict(kept,**stored)) if name!='emx' else stored
            self._store[saved_solver]=None;self._install(saved_solver)
            self.equal_current.set(bool(data.get('equal_current',False)))
            self.run_mode.set(data.get('run_mode','local'))
            for key,auto in self._auto_paths.items():
                if key not in data.get('values',{}) and self.v[key].get().strip()==auto:self.v[key].set('')
            for key,value in data.get('values',{}).items():
                if key in self.v:self.v[key].set(value)
            if data.get('output_is_auto') is True and self.auto_output:
                self.v['output'].set(self.auto_output)
            for key,value in data.get('optimizer',{}).items():
                if key in self.opt:self.opt[key].set(value)
            if 'extra' not in data.get('values',{}): self.v['extra'].set('--3d=*' if data.get('three_d',False) else '--3d=-*')
            elif data.get('three_d',False) and '--3d' not in self.v['extra'].get(): self.v['extra'].set('--3d=* ' + self.v['extra'].get())
            self._auto_paths={}
            self._discover_paths(self.source)
            self.axes={a['name']:a for a in axes};self.mode.set(data.get('mode','sweep'));self.three_d.set(data.get('three_d',False));self.cleanup.set(data.get('cleanup',False))
            for widget,key in ((self.objectives,'objectives'),(self.constraints,'constraints')):widget.delete('1.0','end');widget.insert('1.0',data.get(key,''))
            self._goal_sync_tree()
            charts=data.get('charts',[])
            if not isinstance(charts,list) or any(not isinstance(chart,dict) for chart in charts):raise ValueError('Invalid chart settings.')
            self._clear_charts()
            for spec in charts:self._new_chart(spec,bool(spec.get('new_page')))
            self._render_fields();self._estimate();self._refresh_chart_choices();self.update_plot()
        except Exception as exc:messagebox.showerror('Load settings',str(exc),parent=self)

    def destroy(self):
        if self.is_running or self._result_worker:
            self.request_close(self.destroy);return
        self._history_flush()
        if self._after:
            self.after_cancel(self._after);self._after=None
        if self._plot_after:
            self.after_cancel(self._plot_after);self._plot_after=None
        if self._fit_after:
            self.after_cancel(self._fit_after);self._fit_after=None
        self._hydrate_tasks.put(None)
        super().destroy()
