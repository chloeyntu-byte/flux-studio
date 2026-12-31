#!/usr/bin/env python3
"""Native Tk UI. The backend alone computes and writes layout geometry."""
import datetime
import argparse
import copy
import colorsys
import json
import math
import os
from pathlib import Path
import queue
import re
import sys
import tempfile
import threading
import time
import traceback

# Optional 3D preview (Layout 3D Viewer).  Off unless FLUX_VL3D_ROOT names a VL3D
# checkout; FLUX_VL3D_PYTHONPATH may add a private folder holding PyOpenGL and
# pyopengltk.  prepare_runtime() must run before tkinter is imported.
embed = None
EMBED_NOTE = 'FLUX_VL3D_ROOT is not set'


def _load_embed():
    global embed, EMBED_NOTE
    root = os.environ.get('FLUX_VL3D_ROOT', '').strip()
    if not root:
        return
    if not os.path.isdir(root):
        EMBED_NOTE = 'FLUX_VL3D_ROOT is not a folder: ' + root
        return
    for path in [root] + [p for p in os.environ.get('FLUX_VL3D_PYTHONPATH', '').split(os.pathsep) if p.strip()]:
        if path not in sys.path:
            sys.path.insert(0, path)
    try:
        from native import embed as module
        module.prepare_runtime()
        embed, EMBED_NOTE = module, ''
    except Exception as exc:  # 3D stays off; Flux keeps its 2D preview.
        embed, EMBED_NOTE = None, '3D preview could not be loaded: {}'.format(exc)


_load_embed()
VIEW_MODES = ('2D', '3D Studio', '3D Metal')
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont

from geometry import (AUTO_EXTENT_MARGIN, FORMER_EXTENTS, fill_former_extents, shield_extents, shielding_parameter_active,
                      shielding_role_active, shielding_state)
from structures import (TAP_SWITCHES, tap_enabled, tap_layer_required, role_required, field_applies, option_issue,
                        inferred_values, import_default_value, migrate_design, missing_pack, LEGACY_MODEL, LEGACY_MODELS,
                        pack_required)
import structure_rules
import flux_version
import leg_pins
import runtime_config
import site_detect
import workspace_library
from _vendor.vco_shared.uikit import fieldwork_tk as fw
import ui_kit

ROOT = Path(__file__).resolve().parent
PIN_LABEL_FONT = ('liberation sans', -8)  # Fixed pixels: discreet at every Tk DPI.

TITLE = 'Flux Studio'
COLORS = dict(bg=fw.BG, panel=fw.PANEL, raised=fw.RAISED, border=fw.LINE, text=fw.TEXT, muted=fw.DIM, accent=ui_kit.ACCENT,
              gold=fw.WARN, green=fw.OK, red=fw.ERR, input=ui_kit.INPUT)
# Preview colours by role (the winding carries the Flux yellow).
ROLE_COLORS = dict(body='#F2C230', secondary='#33D1DE', crossing='#F28C4B', tap='#EC5AA5', secondary_tap='#D98FB0', pgs='#6E62A0',
                   ring='#6FAE5C', ground_route='#7FB5FF', other='#95B3CB')
GRID_COLOR, AXIS_COLOR, VIA_COLOR = '#171B18', '#3A423D', '#F6E7B4'
PARTS = {'body': 'Winding', 'crossing': 'Crossover', 'top_crossing': 'Top crossover',
         'bottom_crossing': 'Bottom crossover', 'legs': 'Leads', 'pgs': 'PGS',
         'ring': 'GND ring', 'via': 'Via', 'library': 'Library', 'cell': 'Cell name',
         'parameters': 'Parameters', 'input': 'Parameters', 'system': 'System',
         'technology': 'PDK', 'pdk': 'PDK', 'ground_route': 'Ground route', 'secondary': 'Secondary',
         'tap': 'Center TAP', 'secondary_tap': 'Secondary center TAP'}
ROLES = ['body', 'secondary', 'crossing', 'tap', 'secondary_tap', 'pgs', 'ring', 'ground_route']
DEFAULTS = dict(primary_width=8, secondary_width=8, primary_turns=2, secondary_turns=2, spacing=8, coupling_gap=8,
                terminal_gap=16, leg_pair_gap=30,
                inner_diameter=110, inner_width=10, outer_width=10, gap=8,
                leg_length=45, center_leg_gap=20, pair_leg_gap=15,
                pgs_extent=None, pgs_width=.4, pgs_spacing=4,
                pgs_spine_width=None, pgs_shape='octagon', ring_extent=None, ring_width=5,
                ring_shape='square', pgs_connect_ring=False, ground_route_width=1, pgs_enabled=True, ring_enabled=True)
from backend import SHARED_KEYS, SHARED_ROLES
PREFERRED_MODEL = 'coplanar_transformer'          # shown first when its pack is loaded, else the first structure


def start_cell_name(model):
    """The cell name the form suggests until the user types one."""
    return 'inductor_generated' if 'inductor' in str(model) else 'transformer_generated'


def start_models():
    """The loaded structures, known before any library is (they need no technology)."""
    import backend
    return {entry['id']: entry for entry in backend.models()}


# Style options of the structure packs that declare them (GUI hooks of structure_rules):
#   style_fields   enum fields whose choices the structure's option_issue filters (option combinations);
#   style_inputs   fields whose change re-evaluates those choices (the style fields plus e.g. turns and widths);
#   style_note(style), style_target(style, wanted), fallback_fields: the note under the fields and the fallback of
#   an option the other inputs make infeasible; gui_labels: label overrides; tap_note: added to the TAP note.


def style_fields(model):
    return tuple(structure_rules.hook(model, 'style_fields') or ())


def style_inputs(model=None):
    """Inputs that re-evaluate style options: of ``model``, or of every registered structure."""
    if model is not None:
        return tuple(structure_rules.hook(model, 'style_inputs') or ())
    return tuple(dict.fromkeys(name for unused, names in structure_rules.hooks('style_inputs') for name in names))


LABELS = dict(inner_diameter='Inner opening diameter', inner_width='Inner trace width',
              outer_width='Outer trace width', gap='Winding gap', leg_length='Terminal extension',
              center_leg_gap='Center lead gap', pair_leg_gap='Paired lead gap',
              pgs_extent='PGS radius / half-size', pgs_width='Finger width', pgs_spacing='Finger gap',
              pgs_spine_width='Spine width', ring_extent='Ring inner half-size', ring_width='Ring width',
              ground_route_width='Ground route width', center_tap='Include center TAP',
              primary_center_tap='Primary center TAP (PCT)', secondary_center_tap='Secondary center TAP (SCT)',
              rule_policy='PDK rule checking', winding_style='Winding style', leg_placement='Leg placement',
              crossing_style='Inner lead crossing', leg_pair_gap='Gap between the terminal pairs',
              spacing='Same-winding ring spacing', coupling_gap='Primary-secondary ring gap',
              terminal_gap='Terminal pair edge gap')
# Hover help of the form (what the input does; the label carries the name and the range is added by itself).
FIELD_HELP = dict(
    inner_diameter='Flat-to-flat size of the innermost opening.  The main control of the inductance.',
    width='Metal width of the winding.  Wider: higher Q at low frequency, more capacitance.',
    primary_width='Metal width of the primary winding.', secondary_width='Metal width of the secondary winding.',
    turns='Number of turns.  For a smaller inductance use fewer turns before shrinking the opening.',
    primary_turns='Turns of the primary winding.', secondary_turns='Turns of the secondary winding.',
    spacing='Edge-to-edge distance of neighbouring turns of one winding.',
    coupling_gap='Edge-to-edge distance of a primary turn and its secondary neighbour.  Smaller: stronger coupling.',
    secondary_inner_diameter='Opening of the secondary on its own metal: smaller or larger than the primary.  Blank: primary opening plus the radial offset.',
    secondary_spacing='Turn spacing of the secondary.  Blank: the same as the primary.',
    winding_style='Symmetric interwoven: the turns of the two windings alternate.  Concentric: one winding entirely inside '
                  'the other.  The legacy styles only keep older designs readable.',
    outer_winding='The winding whose turns are outside.',
    leg_placement='Where the terminals leave the coil: on opposite sides or both on one side.',
    crossing_style='How the inner leads pass the outer turns: crossing over each other or straight out.',
    leg_length='How far the terminals reach beyond the coil.', terminal_gap='Edge-to-edge distance of the two leads of one winding.',
    primary_terminal_gap='Lead distance of the primary.', secondary_terminal_gap='Lead distance of the secondary.',
    leg_pair_gap='Distance of the primary and the secondary lead pair on the same side.',
    nested_outer='Which winding has the outer lead pair.',
    center_tap='Bring out the electrical midpoint of the winding, for a supply or bias.',
    primary_center_tap='Bring out the midpoint of the primary.', secondary_center_tap='Bring out the midpoint of the secondary.',
    tap_lead='Auto: the best free path.  Routed: to the cell edge.  Lateral: sideways along the horizontal axis.  None: the pin sits on the tap via.',
    tap_lead_end='Distance of the lead end from the coil centre.', tap_side='The side on which the center tap leaves the coil.',
    lateral_tap_spacing='Edge-to-edge distance of two lateral tap leads.',
    rule_policy='Warn: draw the given sizes and list rule conflicts.  Strict: refuse them.  Shorts and broken windings are always refused.',
    leg_quantization='Rounding of stored designs.  New designs use exact.')
ROLE_HELP = dict(body='Layer of the winding, normally the thickest top metal.', secondary='Layer of the secondary winding.',
                 crossing='Layer of the short bridges below the winding.', tap='Layer of the center-tap lead.  A tap is a winding terminal, not ground.',
                 secondary_tap='Layer of the secondary center-tap lead.')
# Leg Pin manager: everything except legs is dimmed; pins use one loud color.
CANVAS_BG = fw.PLOT_BG
LEG_PIN_COLOR = '#ff5fd2'
LEG_PIN_SELECTED = '#ffffff'
LEG_SELECTED_COLOR = '#ffe27a'
LEG_CLICK_COLOR = '#7dfcff'
RESERVED_PIN_NAMES = ('GND_PGS', 'GND_RING')
LEG_PIN_MIN_PIXELS = 7


class AutoMetal(object):
    """The metal of one role (underpass, TAP) on the Layout page: automatic -- the library default, another metal where that
    finds no room -- until the user picks one or a design names it."""

    def __init__(self, app, role):
        self.app, self.role, self.value = app, role, app.vars[role]
        self.auto = tk.BooleanVar(master=app.root, value=True)
        self.shown = tk.StringVar(master=app.root)              # what the box displays
        self.start = ''                                         # the default the check starts from
        self.box = None
        self.taking = False
        self.value.trace_add('write', self._written)

    def supported(self):
        import backend
        return self.role in backend.automatic_roles(self.app.current_model)

    def active(self):
        return bool(self.auto.get()) and self.supported()

    def line(self, form, tab, title, help=''):
        widget = ttk.Combobox(form, textvariable=self.shown, state='readonly', width=12)
        widget.bind('<<ComboboxSelected>>', lambda _e: self.value.set(self.shown.get()))
        self.app._form_line(form, self.role, tab, title, widget, help=help)
        self.box = ttk.Checkbutton(form, text='Automatic: a metal that fits', variable=self.auto, command=self._toggled)
        self.box.grid(row=form.next_row, column=0, columnspan=3, sticky='w', pady=3)
        form.next_row += 1
        self.app.field_rows[self.role].append(self.box)
        ui_kit.Tooltip(self.box, 'On: the library default; where its vias or wires find no room, the highest metal that '
                       'fits (a warning says so).  Off, or after picking a metal: that metal, whatever fits.')
        self.show()
        return widget

    def show(self):
        value = self.value.get()
        self.shown.set('auto · ' + value if value and self.active() else value)

    def set_auto(self, value):
        self.auto.set(value)
        self.show()

    def _written(self, *_args):
        if not self.app.suspended:
            self.auto.set(False)                                # picked by the user
        elif not self.taking:
            self.start = self.value.get()
        self.show()

    def _toggled(self):
        if self.auto.get():
            self.start = self.app._preferred_layer(self.role, prefer_defaults=True)
        self.show()
        self.app.invalidate()

    def take(self, metal):
        """The metal the check drew with."""
        was_suspended, self.app.suspended, self.taking = self.app.suspended, True, True
        try:
            self.value.set(metal)
        finally:
            self.app.suspended, self.taking = was_suspended, False


def automatic_metals(controller):
    """{role: AutoMetal} of the metals the draft leaves to the check (none for a controller without the switches)."""
    return {role: metal for role, metal in getattr(controller, 'auto_metals', {}).items() if metal.active()}


def import_fallback(entry, default):
    """Value for a schema field absent from an imported file or preset.

    ``import_default: True`` only marks a field that is filled on import with its
    schema default.  Any other value is the value an older file implied, for
    example ``winding_style: legacy_spiral`` for coplanar transformers saved
    before the symmetric interwoven winding existed.
    """
    value = entry.get('import_default')
    if value is None or isinstance(value, bool):
        return default
    return copy.deepcopy(value)


def dim_color(color, keep=0.3, background=CANVAS_BG):
    """Blend a #rrggbb color toward the canvas background."""
    try:
        source = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
        target = [int(background[i:i + 2], 16) for i in (1, 3, 5)]
    except (TypeError, ValueError, IndexError):
        return color
    return '#{:02x}{:02x}{:02x}'.format(*(round(t + (s - t) * keep) for s, t in zip(source, target)))


def preview_with_legs(design):
    """Background preview that also reports the terminal legs.

    Custom leg pins replace the default pins that identify legs, so the legs
    are taken from the same design previewed without its leg-pin layout.
    """
    import backend
    from technology import drawing_grid
    result = backend.preview(design)
    if not isinstance(result, dict):
        return result
    try:
        entry = backend.LIBRARIES.get(design.get('library')) or {}
        grid = entry.get('grid') or (drawing_grid(entry['_tech']) if entry.get('_tech') else 0.001)
        base = result
        if design.get('leg_pins'):
            stripped = dict(design)
            stripped.pop('leg_pins', None)
            base = backend.preview(stripped)
        geometry = base.get('geometry') if isinstance(base, dict) else None
        if isinstance(geometry, dict) and geometry.get('ports'):
            lines = leg_pins.legs(geometry, grid)
            ids = {leg['id'] for leg in lines}
            result.update(leg_lines=lines, leg_default=leg_pins.default_layout(geometry, grid), leg_grid=grid,
                          leg_reserved=sorted({port['name'] for port in geometry['ports'] if port.get('name') not in ids}))
    except Exception as exc:  # Leg discovery must never hide the real preview.
        result['leg_lines_error'] = str(exc)
    return result


def leg_segments(centerline):
    """Centerline segments walked from the free end: (start, end, a, b)."""
    points = centerline[::-1]
    rows, walked = [], 0.0
    for a, b in zip(points, points[1:]):
        span = math.hypot(b[0] - a[0], b[1] - a[1])
        if span > 1e-12:
            rows.append((walked, walked + span, a, b))
        walked += span
    return rows


def leg_project(leg, x, y):
    """(distance to centerline, distance from free end, segment) of the nearest point."""
    best = None
    for s0, s1, a, b in leg_segments(leg['centerline']):
        dx, dy = b[0] - a[0], b[1] - a[1]
        span = s1 - s0
        t = max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / (span * span)))
        px, py = a[0] + dx * t, a[1] + dy * t
        distance = math.hypot(x - px, y - py)
        if best is None or distance < best[0]:
            best = (distance, s0 + t * span, (s0, s1))
    return best


def leg_point(leg, distance):
    """World point at ``distance`` from the free end along the centerline."""
    segments = leg_segments(leg['centerline'])
    for s0, s1, a, b in segments:
        if distance <= s1 or (s0, s1, a, b) == segments[-1]:
            t = max(0.0, min(1.0, (distance - s0) / (s1 - s0)))
            return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
    return tuple(leg['centerline'][-1])


def editor_pin(leg, pin, grid):
    """Ratio form of an absolute pin for the editor; ``_source`` keeps the stored pin for saving it unchanged."""
    shown = leg_pins.as_ratio(leg, pin, grid) or dict(name=pin['name'], ratio=0.0, length=pin['length'])
    shown['_source'] = copy.deepcopy(pin)
    shown['_shown'] = dict(name=shown['name'], ratio=shown['ratio'], length=shown['length'], contact=shown.get('contact'))
    return shown


PORT_KINDS = {None: 'Leg end', 'edge': 'Leg end', 'bottom': 'From below'}
PORT_CHOICES = ('Leg end', 'From below')


def settle_contact(pin, distance, before=0.0):
    """The EMX port of an added or moved pin (``distance``, ``before``: um from the free end): inside the leg it is
    fed from below; one that comes to the free end goes through the end again."""
    if distance > 1e-9:
        pin['contact'] = 'bottom'
    elif before > 1e-9:
        pin.pop('contact', None)


def stored_pin(pin):
    """The pin to save: the original absolute pin when the editor did not change it, else the edited ratio pin."""
    source, shown = pin.get('_source'), pin.get('_shown')
    if source is not None and shown is not None and pin['name'] == shown['name'] and \
            abs(pin['ratio'] - shown['ratio']) <= 1e-12 and abs(pin['length'] - shown['length']) <= 1e-12 and \
            pin.get('contact') == shown.get('contact'):
        return copy.deepcopy(source)
    return {key: copy.deepcopy(value) for key, value in pin.items() if not key.startswith('_')}


def same_stored(pins, reference):
    """Whether saved pins equal the default pins in every field (numbers within 1e-9)."""
    def same(a, b):
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
            return abs(a - b) <= 1e-9
        if isinstance(a, dict) and isinstance(b, dict):
            return set(a) == set(b) and all(same(a[k], b[k]) for k in a)
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
        return a == b
    clean = [{k: v for k, v in ref.items() if not str(k).startswith('_')} for ref in reference]
    return len(pins) == len(clean) and all(same(p, r) for p, r in zip(pins, clean))


def same_pins(pins, reference):
    return len(pins) == len(reference) and all(
        pin['name'] == ref['name'] and 'ratio' in pin and abs(pin['ratio'] - ref['ratio']) <= 1e-9 and
        abs(pin['length'] - ref['length']) <= 1e-6 for pin, ref in zip(pins, reference))


def pin_annotations(geometry, layer_visible, xy, width, height):
    """Keep each label close to its visible, actual pin rectangle."""
    result = []
    for port in (geometry or {}).get('ports', []):
        layer, box = port.get('layer', ''), port.get('bbox')
        if not layer_visible.get(layer, True) or not TransformerApp._bounds_valid(box):
            continue
        x0, y0 = xy(*box[0])
        x1, y1 = xy(*box[1])
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        region = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        if region[2] <= 0 or region[0] >= width or region[3] <= 0 or region[1] >= height:
            continue
        result.append(dict(name=str(port.get('name', '')), layer=layer,
                           kind=port.get('kind', 'signal'), region=region, point=(x, y)))
    return result


def pin_layer_colors(geometry):
    """Assign distinct colors using the complete layer set, independent of visibility."""
    layers = sorted({item.get('layer') for group in ('polygons', 'ports')
                     for item in (geometry or {}).get(group, []) if item.get('layer')})
    colors = {}
    for index, layer in enumerate(layers):
        rgb = colorsys.hsv_to_rgb((0.52 + index / max(1, len(layers))) % 1, .62, .98)
        colors[layer] = '#{:02x}{:02x}{:02x}'.format(*(round(v * 255) for v in rgb))
    return colors


def pin_label_offset(pin, text_box, regions, label_boxes, width, height):
    """Place a label locally using Tk's measured bounds, with a transparent fallback."""
    x0, y0, x1, y1 = text_box
    left, top, right, bottom = x0 - 1, y0 - 1, x1 + 1, y1 + 1
    rx0, ry0, rx1, ry1 = pin['region']
    w, h = right - left, bottom - top
    # Keep clear of title and footer where practical on small canvases.
    margin_y = 25 if height >= 100 else 4
    bounds = (4, margin_y, width - 4, height - margin_y)
    center_x, center_y = (rx0 + rx1) / 2, (ry0 + ry1) / 2
    for step in range(3):
        gap_x, gap_y = 3 + step * 16, 3 + step * (h + 3)
        candidates = [(center_x - w / 2, ry0 - gap_y - h),
                      (center_x - w / 2, ry1 + gap_y),
                      (rx0 - gap_x - w, center_y - h / 2),
                      (rx1 + gap_x, center_y - h / 2),
                      (rx0 - gap_x - w, ry0 - 3 - h),
                      (rx1 + gap_x, ry0 - 3 - h),
                      (rx0 - gap_x - w, ry1 + 3),
                      (rx1 + gap_x, ry1 + 3)]
        for bx, by in candidates:
            # Small edge corrections prevent an otherwise valid local candidate
            # from falling just outside the title/footer safe area.
            if bounds[2] - bounds[0] >= w and bounds[3] - bounds[1] >= h:
                clamped_x = max(bounds[0], min(bounds[2] - w, bx))
                clamped_y = max(bounds[1], min(bounds[3] - h, by))
                if abs(clamped_x - bx) <= 16 and abs(clamped_y - by) <= 16:
                    bx, by = clamped_x, clamped_y
            box = (bx, by, bx + w, by + h)
            if box[0] < bounds[0] or box[1] < bounds[1] or box[2] > bounds[2] or box[3] > bounds[3]:
                continue
            if any(box[0] < r[2] + 2 and box[2] > r[0] - 2 and
                   box[1] < r[3] + 2 and box[3] > r[1] - 2 for r in regions):
                continue
            if any(box[0] < r[2] and box[2] > r[0] and box[1] < r[3] and box[3] > r[1]
                   for r in label_boxes):
                continue
            return bx - left, by - top, box, False
    # The visible part of a huge or crowded pin can have no room around it.
    # Keep its name on that pin without an opaque rectangle hiding the fill.
    cx = (max(0, rx0) + min(width, rx1)) / 2
    cy = (max(0, ry0) + min(height, ry1)) / 2
    if width >= w:
        cx = max(bounds[0] + w / 2, min(bounds[2] - w / 2, cx))
    if bounds[3] - bounds[1] >= h:
        cy = max(bounds[1] + h / 2, min(bounds[3] - h / 2, cy))
    dx, dy = cx - (left + right) / 2, cy - (top + bottom) / 2
    box = (left + dx, top + dy, right + dx, bottom + dy)
    return dx, dy, box, True


def reject_constant(value):
    raise ValueError('Parameters cannot contain NaN or Infinity.')


def boolean_value(value):
    """Decode checkbox/StringVar values without treating the text 'false' as true."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        return {'1': True, 'true': True, 'on': True, 'yes': True,
                '0': False, 'false': False, 'off': False, 'no': False}.get(value.strip().lower())
    return None


def normalize_messages(messages, part='parameters'):
    result = []
    for item in (messages if isinstance(messages, list) else [])[:100]:
        if isinstance(item, str):
            result.append(dict(part=part, message=item, fields=[]))
        elif isinstance(item, dict):
            result.append(dict(part=str(item.get('part', part)),
                               code=str(item.get('code') or ''),
                               message=str(item.get('message') or item.get('code') or 'Validation failed'),
                               fields=[v for v in item.get('fields', []) if isinstance(v, str)][:30]))
    return result


def library_provenance(library):
    """Keep warning/draft identity separate for equal names in other workspaces."""
    library = library or {}
    technology = library.get('technology')
    if isinstance(technology, dict):
        technology = technology.get('name') or technology.get('library')
    return tuple(str(library.get(key) or '') for key in
                 ('name', 'workspace', 'cds_lib', 'library_path', 'technology_path')) + (str(technology or ''),)


def merge_messages(*groups):
    merged, seen = [], set()
    for group in groups:
        for message in normalize_messages(group):
            key = (message['part'], message.get('code', ''), message['message'], tuple(message['fields']))
            if key not in seen:
                merged.append(message)
                seen.add(key)
    return merged


class ScrollPage(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, bg=COLORS['panel'], bd=0, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')
        self.content = ttk.Frame(self.canvas, padding=(14, 14))
        self.window = self.canvas.create_window(0, 0, anchor='nw', window=self.content)
        self.content.bind('<Configure>', lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(self.window, width=e.width))


class TransformerApp:
    bound_library = None             # class defaults: controllers built without __init__ (tests) read them
    bound_request = None
    workspace_warnings = ()
    library_dialog = None

    def __init__(self, root, launch_context=None, technology=None):
        self.root = root
        root.title(TITLE)
        root.geometry('{}x{}'.format(min(1440, root.winfo_screenwidth() - 60), min(920, root.winfo_screenheight() - 90)))
        root.minsize(1020, 680)
        root.configure(bg=COLORS['bg'])
        self.context = None
        self.source_context = copy.deepcopy(launch_context)
        self.models = start_models()
        self.current_model = PREFERRED_MODEL if PREFERRED_MODEL in self.models else next(iter(self.models))
        self.body_drafts = {}
        self.applied_design = None
        self.preview_library = None
        self.dirty = True
        self.parameter_controls = []
        self.library = None
        self.bound_library = None          # workspace library the session is locked to (name)
        self.bound_request = None          # (name, workspace, cds_lib) of the last bind
        self.workspace_warnings = []       # conflicts between a hand-off and the bound library's technology
        self.library_dialog = None
        self.warned_library_provenances = set()
        self.geometry = None
        self.geometry_design = None
        self.revision = 0
        self.preview_revision = -1
        self.preview_ok = False
        self.suspended = True
        self.context_busy = False
        self.library_error, self.library_request, self._queue_shown = '', None, ''     # the last read of a library
        self.preview_busy = False
        self.generating = False
        self.close_pending = False
        self.closed = False
        self.preview_after = None
        self.redraw_after = None
        self.preview_task = None
        self.tasks = queue.Queue()
        self.results = queue.Queue()
        self.task_id = 0
        self.field_widgets = {}
        self.field_tabs = {}
        self.layer_visible = {}
        self.layer_flags = {}
        self.messages = {}
        self.zoom = 1.0
        self.view = None
        self.pan_start = None
        self.last_job = ''
        self.generated_target = None
        self.preset_busy = False
        self.preview_errors = []
        self.leg_mode = False
        self.style_refresh = None
        self.rendered_fields = None
        self.style_note = None
        self.leg_lines = []
        self.leg_default = {}
        self.leg_grid = 0.001
        self.leg_reserved = []
        self.leg_layout = {}
        self.leg_selected = None
        self.leg_pin_selected = None
        self.leg_clicks = {}
        self.leg_pins_draft = None
        self.leg_preview_pending = False
        self.leg_tree_syncing = False
        self.press_at = None
        self.leg_status = tk.StringVar(value='Leg pins: default')
        self.kept_status = ''                          # import notes that outlive the automatic check
        self.leg_info = tk.StringVar(value='')
        self.leg_name_var = tk.StringVar()
        self.leg_distance_var = tk.StringVar()
        self.leg_length_var = tk.StringVar()
        self.vars = {name: (tk.BooleanVar(value=value) if isinstance(value, bool) else
                           tk.StringVar(value='' if value is None else str(value))) for name, value in DEFAULTS.items()}
        self.spine_follow = tk.BooleanVar(value=True)
        self.extent_lines = {}                         # {size that can follow the coil: its switch and hint}
        self.vars.update({role: tk.StringVar(value=value) for role, value in
                          dict(body='M9', secondary='AP', crossing='AP', tap='', secondary_tap='', pgs='M1', ring='AP', ground_route='M2').items()})
        self.auto_metals = {role: AutoMetal(self, role) for role in ('crossing', 'tap')}
        self.vars.update(library=tk.StringVar(), cell=tk.StringVar(value=start_cell_name(self.current_model)),
                         structure=tk.StringVar(value='layout'), preset=tk.StringVar(),
                         preset_name=tk.StringVar(), model=tk.StringVar(value=self.current_model))
        self.model_selection = tk.StringVar(value=self.models[self.current_model]['title'])
        self.live_preview = tk.BooleanVar(value=True)
        self.live_after = None
        self.draft_invalid = False
        self.draft_status = tk.StringVar(value='')
        self.connection = tk.StringVar(value='Identifying libraries and attached PDKs...')
        self.library_info = tk.StringVar(value='Metals and via rules come from the technology attached to the library.')
        self.runtime_info = tk.StringVar(value='Runtime: identifying the current workspace and Cadence installation...')
        self.preview_state = tk.StringVar(value='Waiting for PDK information')
        self.metrics = tk.StringVar(value='')
        initial = 'Reading the library and its technology (about 20 seconds)...'
        if os.environ.get('FLUX_VL3D_ROOT', '').strip() and EMBED_NOTE:
            initial = '3D preview off: ' + EMBED_NOTE  # configured but not loadable
        self.status = tk.StringVar(value=initial)
        self._styles()
        self._build()
        self.compact = None
        root.bind('<Configure>', self._responsive)
        root.report_callback_exception = self._callback_error
        for name in list(DEFAULTS) + ROLES + ['cell', 'structure']:
            self.vars[name].trace_add('write', self._changed)
            if name in style_inputs():
                self.vars[name].trace_add('write', self._style_changed)
        self.suspended = False
        threading.Thread(target=self._worker, name='TransformerLayoutWorker', daemon=True).start()
        self.root.after(60, self._poll)
        self._startup_draft = {name: str(self.vars[name].get()) for name in DEFAULTS}
        if technology:
            self.root.after(120, self.open_example if str(technology) == 'example' else lambda: self.open_technology(technology))
        else:
            self.root.after(120, self.startup_library)
        root.protocol('WM_DELETE_WINDOW', self.close)

    def _styles(self):
        ui_kit.apply_theme(self.root)
        # canvas text: the theme's family at fixed roles
        self.canvas_font = (ui_kit.fonts(self.root)['body'][0], 9)

    def _build(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        fw.header(self.root, 'Flux Studio', 'RF passive layout and EM', right=self._global_actions).grid(row=0, column=0, sticky='ew')
        self.workspace_tabs = ttk.Notebook(self.root, style='Main.TNotebook')
        self.workspace_tabs.grid(row=1, column=0, sticky='nsew')
        self.layout_page = ttk.Frame(self.workspace_tabs)
        self.layout_page.columnconfigure(0, weight=1)
        self.layout_page.rowconfigure(1, weight=1)
        self.workspace_tabs.add(self.layout_page, text='Layout')
        self._build_target(self.layout_page)

        body = ttk.Frame(self.layout_page, padding=(16, 12, 16, 0))
        body.grid(row=1, column=0, sticky='nsew')
        body.rowconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        left = ttk.Frame(body, width=384)
        self.left_panel = left
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 16))
        left.grid_propagate(False)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        head = ttk.Frame(left)
        self.param_head = head
        head.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        head.columnconfigure(0, weight=1)
        self.model_combo = ttk.Combobox(head, textvariable=self.model_selection, state='readonly',
                                        values=[model['title'] for model in self.models.values()])
        self.model_combo.grid(row=0, column=0, sticky='ew')
        self.model_combo.bind('<<ComboboxSelected>>', self._model_selected)
        ui_kit.Tooltip(self.model_combo, lambda: self.models.get(self.current_model, {}).get('description', ''))
        self.preset_button = ttk.Menubutton(head, text='Presets', width=8)
        self.preset_button.grid(row=0, column=1, padx=(8, 0))
        self.preset_menu = tk.Menu(self.preset_button, tearoff=False, postcommand=self._fill_preset_menu)
        self.preset_button.configure(menu=self.preset_menu)
        self.preset_names = []
        self.notebook = ttk.Notebook(left)
        self.notebook.grid(row=1, column=0, sticky='nsew')
        self.pages = {}
        self.field_rows = {}
        for key, title in [('body', 'Winding'), ('pgs', 'Shield (PGS)'), ('ring', 'Ground ring')]:
            page = ScrollPage(self.notebook)
            self.notebook.add(page, text=title)
            self.pages[key] = page
        self._body_fields()
        self._pgs_fields()
        self._ring_fields()
        apply_panel = ttk.Frame(left, padding=(0, 10, 0, 0))
        self.apply_panel = apply_panel
        apply_panel.grid(row=2, column=0, sticky='ew')
        apply_panel.columnconfigure(1, weight=1)
        live = ttk.Checkbutton(apply_panel, text='Live preview', variable=self.live_preview, command=self._live_toggled)
        live.grid(row=0, column=0, sticky='w')
        ui_kit.Tooltip(live, 'On: the preview follows every valid edit.  Off: edits wait until you press Apply.')
        ttk.Label(apply_panel, textvariable=self.draft_status, style='Muted.TLabel').grid(row=0, column=1, sticky='w', padx=(12, 8))
        self.apply_button = ttk.Button(apply_panel, text='Apply', command=self.apply_parameters)
        self.apply_button.grid(row=0, column=2, sticky='e')
        self.leg_panel = self._build_leg_panel(left)
        self.leg_panel.grid(row=0, column=0, rowspan=3, sticky='nsew')
        self.leg_panel.grid_remove()

        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        self._build_preview_tools(right)
        area = ttk.Frame(right)
        area.grid(row=1, column=0, sticky='nsew')
        area.rowconfigure(0, weight=1)
        area.columnconfigure(0, weight=1)
        area.grid_propagate(False)  # the 2D/3D swap must not resize the preview area
        self.preview_area = area
        self.canvas = tk.Canvas(area, bg=CANVAS_BG, highlightbackground=COLORS['border'], highlightthickness=1, bd=0, cursor='fleur')
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.canvas.bind('<Configure>', self._canvas_resize)
        self.canvas.bind('<ButtonPress-1>', self._pan_press)
        self.canvas.bind('<B1-Motion>', self._pan_move)
        self.canvas.bind('<ButtonRelease-1>', self._pan_release)
        self.canvas.bind('<Double-Button-1>', self._canvas_double)
        self.canvas.bind('<Escape>', lambda _e: self.leg_drag_cancel())
        self.canvas.bind('<Delete>', lambda _e: self.delete_leg_pin() if self.leg_mode else None)
        self.canvas.bind('<BackSpace>', lambda _e: self.delete_leg_pin() if self.leg_mode else None)
        self._build_messages(right)
        self.root.bind_all('<MouseWheel>', self._wheel)
        self.root.bind_all('<Button-4>', self._wheel)
        self.root.bind_all('<Button-5>', self._wheel)

        bottom = ttk.Frame(self.layout_page, padding=(16, 10, 16, 12))
        self.bottom_frame = bottom
        bottom.grid(row=2, column=0, sticky='ew')
        bottom.columnconfigure(0, weight=1)
        self.status_chip = fw.StatusChip(bottom, bg=fw.PANEL)
        self.status_chip.grid(row=0, column=0, sticky='w')
        ui_kit.Tooltip(self.status_chip, self.status.get)
        self.refresh_status = ui_kit.bind_status(self.status, self.status_chip,
                                                 lambda: self.generating or self.context_busy or self.preview_busy)
        self.progress = ttk.Progressbar(bottom, mode='indeterminate', length=120)
        self.progress.grid(row=0, column=1, padx=(12, 16))
        self.progress.grid_remove()
        ttk.Label(bottom, text='New cell').grid(row=0, column=2, padx=(0, 8))
        self.cell_entry = ttk.Entry(bottom, textvariable=self.vars['cell'], width=28)
        self.cell_entry.grid(row=0, column=3)
        ui_kit.Tooltip(self.cell_entry, 'Name of the layout cell to create in the target library.  An existing cell is never overwritten.')
        self.field_widgets['cell'] = self.cell_entry
        self.generate_button = ttk.Button(bottom, text='Generate layout', style='Primary.TButton', command=self.generate)
        self.generate_button.grid(row=0, column=4, padx=(12, 0))
        ui_kit.Tooltip(self.generate_button, self.generate_block_reason)
        self.update_controls()
        self.redraw()
        from emx_page import EMXPage
        self.emx_page = EMXPage(self.workspace_tabs, self.emx_source)
        self.emx_page.get_workspace = lambda: (self.library or {}).get('workspace')      # its history of runs
        self.emx_page.open_export = self.open_export
        self.workspace_tabs.add(self.emx_page, text='EM simulation')
        from passive_top_page import PassiveTopPage
        self.passive_page = PassiveTopPage(self.workspace_tabs, lambda: self.library, self.emx_page.shared_files, self.open_export,
                                           self.bind_workspace_library)
        self.workspace_tabs.add(self.passive_page, text='Passive_TOP')
        self.emx_page.use_candidate = self.use_candidate
        self.workspace_tabs.bind('<<NotebookTabChanged>>', self._workspace_selected)

    def check_environment(self):
        window, panel = ui_kit.window(self.root, 'Environment check', 'Tools, technology and solver files found on this machine')
        report = ui_kit.text_box(panel, wrap='word', width=100, height=22)
        scroll = ttk.Scrollbar(panel, command=report.yview)
        scroll.pack(side='right', fill='y')
        report.configure(yscrollcommand=scroll.set)
        report.pack(fill='both', expand=True)
        for tag, color in (('PASS', COLORS['green']), ('WARN', COLORS['gold']), ('FAIL', COLORS['red']), ('NOT TESTED', COLORS['muted'])):
            report.tag_configure(tag, foreground=color)
        report.insert('1.0', 'Checking…')
        report.configure(state='disabled')
        ui_kit.show(window, self.root)

        tk_version = str(window.tk.call('package', 'provide', 'Tk'))
        try:
            photo = tk.PhotoImage(master=window, data=b'P6\n1 1\n255\n\x00\x00\x00', format='ppm')
            tk_photo = (photo.width(), photo.height()) == (1, 1)
        except tk.TclError:
            tk_photo = False
        library = self.library or {}
        if library.get('available'):
            warnings = self._library_warnings()
            layout_status = '{} [Layout] Current PDK: {}'.format(
                'WARN' if warnings else 'PASS', self.library_info.get())
            if warnings:
                layout_status += '\n' + '\n'.join('  ' + entry['message'] for entry in warnings)
        else:
            layout_status = 'NOT TESTED [Layout] Current PDK: Select a readable design library.'
        result = queue.Queue()

        def work():
            try:
                from flux_doctor import check_environment, format_report
                result.put(format_report(check_environment(tk_patchlevel=tk_version, tk_photo=tk_photo)))
            except (ImportError, OSError, RuntimeError, ValueError) as exc:
                result.put('Environment check failed. {}'.format(exc))

        def poll():
            if not window.winfo_exists():
                return
            try:
                message = result.get_nowait()
            except queue.Empty:
                self.root.after(100, poll)
                return
            report.configure(state='normal')
            report.delete('1.0', 'end')
            for line in (message + '\n\n' + layout_status).splitlines(True):
                report.insert('end', line, next((tag for tag in ('PASS', 'WARN', 'FAIL', 'NOT TESTED') if line.startswith(tag)), ''))
            report.configure(state='disabled')

        threading.Thread(target=work, daemon=True).start()
        self.root.after(100, poll)

    def _global_actions(self, parent):
        """Header actions: the target library, open / save a design, and the rarely used rest under More."""
        self.library_button_text = tk.StringVar(master=self.root, value='Choose library…')
        self.target_toggle = ttk.Button(parent, textvariable=self.library_button_text, command=self.toggle_target)
        self.target_toggle.pack(side='left')
        ui_kit.Tooltip(self.target_toggle, 'Target library and its technology.  Click to change it or to see the details.')
        self.import_button = ttk.Button(parent, text='Open…', style='Bar.TButton', command=self.import_design)
        self.import_button.pack(side='left', padx=(12, 0))
        ui_kit.Tooltip(self.import_button, 'Open a design file (JSON) or a hand-off package from Design Studio.')
        self.export_button = ttk.Button(parent, text='Save as…', style='Bar.TButton', command=self.export_design)
        self.export_button.pack(side='left')
        ui_kit.Tooltip(self.export_button, 'Save the current parameters as a design file (JSON).')
        self.hand_on_button = ttk.Button(parent, text='Export…', style='Bar.TButton', command=self.open_export)
        self.hand_on_button.pack(side='left')
        ui_kit.Tooltip(self.hand_on_button, 'Files for the next tool: design, S-parameters with their ports, updated interface, GDS.')
        more = ttk.Menubutton(parent, text='More', style='Bar.TMenubutton')
        more.pack(side='left')
        menu = tk.Menu(more, tearoff=False)
        menu.add_command(label='Load library…', command=self.custom_library)
        menu.add_command(label='Reload library', command=self.load_context)
        menu.add_command(label='Open technology file…', command=self.open_technology)
        menu.add_command(label='Open example technology', command=self.open_example)
        menu.add_command(label='Check the layout again', command=self.recheck_applied)
        menu.add_separator()
        menu.add_command(label='Packs…', command=self.open_packs)
        menu.add_command(label='Environment check', command=self.check_environment)
        menu.add_command(label='Open SNPFit Studio', command=self.open_snpfit_studio)
        more.configure(menu=menu)
        self.more_menu = menu

    def open_passive_top(self, interface=None, profile=None):
        self.workspace_tabs.select(self.passive_page)
        return self.passive_page.open_profile(profile) if profile else self.passive_page.open_interface(interface)

    def use_candidate(self, row):
        """A result of the EM page as the coil of a Passive_TOP magnet."""
        self.workspace_tabs.select(self.passive_page)
        return self.passive_page.use_candidate(row)

    def open_packs(self):
        from tool_windows import PacksWindow
        self.packs_window = PacksWindow(self.root, status=self.status.set)
        return self.packs_window

    def export_rows(self):
        """What can be handed on now: the design, the selected EM result, the files of the last Passive_TOP run."""
        import flux_export
        from backend import public_source_context
        try:
            design = self.collect_design()
            errors = self.local_errors(design)
            problem = errors[0]['message'] if errors else None
        except (TypeError, ValueError) as exc:
            design, problem = None, str(exc)
        page = self.emx_page
        selected = page.results.selection()
        row = page.rows.get(selected[0]) if selected else None
        return [flux_export.design_row(design, problem, public_source_context(self.source_context)),
                flux_export.candidate_row(row, getattr(page.campaign, 'output_dir', None))] + flux_export.passive_rows(self.passive_page.run_dir)

    def open_export(self):
        from tool_windows import ExportWindow

        def done(folder, files):
            self.export_folder = folder
            self.status.set('%d files exported to %s' % (len(files), folder))
        self.export_window = ExportWindow(self.root, self.export_rows(), getattr(self, 'export_folder', ''), done)
        return self.export_window

    def open_snpfit_studio(self):
        """Start the SNPFit that flux_results finds; say why when it cannot be found or does not stay up."""
        import flux_results
        output = tempfile.TemporaryFile()                  # anonymous: nothing is left behind
        try:
            process = flux_results.start_snpfit_studio(output)
        except (OSError, ValueError) as error:
            output.close()
            messagebox.showerror('SNPFit Studio', str(error), parent=self.root)
            return
        def watch(remaining):
            code = process.poll()
            if code is None and remaining:
                self.root.after(500, watch, remaining - 1)
                return
            if code:
                output.seek(0)
                text = output.read().decode('utf-8', 'replace').strip()
                messagebox.showerror('SNPFit Studio', 'SNPFit Studio did not start (exit %s).\n\n%s'
                                     % (code, text[-1500:]), parent=self.root)
            output.close()
        watch(120)                  # finding an interpreter for it can take several seconds

    def _build_target(self, parent):
        """Library panel (folded): the target library, its technology and the Cadence runtime in use."""
        target = ttk.Frame(parent, style='Raised.TFrame', padding=(16, 12))
        self.target_frame = target
        target.grid(row=0, column=0, sticky='ew', padx=16, pady=(12, 0))
        target.grid_remove()
        target.columnconfigure(4, weight=1)
        ttk.Label(target, text='Target library', style='Raised.TLabel').grid(row=0, column=0, padx=(0, 10))
        self.library_combo = ttk.Combobox(target, textvariable=self.vars['library'], state='readonly', width=30)
        self.library_combo.grid(row=0, column=1)
        self.library_combo.bind('<<ComboboxSelected>>', self._library_changed)
        self.field_widgets['library'] = self.library_combo
        self.custom_button = ttk.Button(target, text='Load another…', command=self.custom_library)
        self.custom_button.grid(row=0, column=2, padx=(10, 0))
        self.context_button = ttk.Button(target, text='Reload', command=self.load_context)
        self.context_button.grid(row=0, column=3, padx=(8, 0))
        ttk.Label(target, textvariable=self.connection, style='Raised.TLabel', foreground=COLORS['muted']).grid(row=0, column=4, sticky='e')
        self.library_detail_label = ttk.Label(target, textvariable=self.library_info, style='Raised.TLabel', foreground=COLORS['muted'],
                                              wraplength=1160, justify='left')
        self.library_detail_label.grid(row=1, column=0, columnspan=5, sticky='w', pady=(10, 0))
        self.runtime_detail_label = ttk.Label(target, textvariable=self.runtime_info, style='Raised.TLabel', foreground=COLORS['muted'],
                                              wraplength=1160, justify='left')
        self.runtime_detail_label.grid(row=2, column=0, columnspan=5, sticky='w', pady=(4, 0))
        self.structure_buttons = []      # lead routing is a coplanar_transformer option (crossing_style), not a selector here

    def _build_preview_tools(self, parent):
        tools = ttk.Frame(parent, padding=(0, 0, 0, 8))
        self.preview_tools = tools
        tools.grid(row=0, column=0, sticky='ew')
        tools.columnconfigure(1, weight=1)
        self.legend = ttk.Frame(tools)
        self.legend.grid(row=0, column=0, sticky='w')
        self.leg_status_label = ttk.Label(tools, textvariable=self.leg_status, style='Muted.TLabel')
        self.leg_status_label.grid(row=0, column=1, sticky='e', padx=(12, 8))
        self.leg_status_label.grid_remove()             # shown for custom pins and pin errors
        self.leg_restore_button = ttk.Button(tools, text='Restore default pins', style='Small.TButton', command=self.restore_applied_leg_pins)
        self.leg_restore_button.grid(row=0, column=2, padx=(0, 8))
        self.leg_restore_button.grid_remove()
        self.leg_button = ttk.Button(tools, text='Leg pins', command=self.toggle_leg_mode)
        self.leg_button.grid(row=0, column=3, padx=(0, 12))
        ui_kit.Tooltip(self.leg_button, 'Place, name and move the pins on the terminal leads.')
        self.view_mode = tk.StringVar(master=self.root, value='2D')
        self.preview3d = None
        self._pin3d_after = None
        if embed is not None:
            self.view_combo = ui_kit.Segmented(tools, self.view_mode, [(mode, mode.replace('3D ', '3D ')) for mode in VIEW_MODES], command=self.switch_view)
            self.view_combo.grid(row=0, column=4, padx=(0, 12))
        elif os.environ.get('FLUX_VL3D_ROOT', '').strip():
            # 3D was requested but cannot load: say why instead of silently hiding it.
            note = '3D unavailable: ' + EMBED_NOTE
            self.view_note = ttk.Label(tools, text='3D unavailable', style='Warn.TLabel')
            self.view_note.help = ui_kit.Tooltip(self.view_note, note)
            self.view_note.grid(row=0, column=4, padx=(0, 12))
        zoom = ttk.Frame(tools)
        zoom.grid(row=0, column=5)
        ttk.Button(zoom, text='−', width=2, style='Bar.TButton', command=lambda: self.zoom_view(.8)).pack(side='left')
        self.zoom_label = ttk.Label(zoom, text='100%', style='Muted.TLabel', width=5, anchor='center')
        self.zoom_label.pack(side='left')
        ttk.Button(zoom, text='+', width=2, style='Bar.TButton', command=lambda: self.zoom_view(1.25)).pack(side='left')
        ttk.Button(zoom, text='Fit', style='Bar.TButton', width=4, command=self.fit_view).pack(side='left')

    def _build_messages(self, parent):
        """Size line and the check results: one line, unfolded when something must be fixed."""
        diagnostics = ttk.Frame(parent, padding=(0, 8, 0, 0))
        self.diagnostics_frame = diagnostics
        diagnostics.grid(row=2, column=0, sticky='ew')
        diagnostics.columnconfigure(1, weight=1)
        self.validation_label = ttk.Label(diagnostics, text='Waiting for a technology.', style='Muted.TLabel', cursor='hand2')
        self.validation_label.grid(row=0, column=0, sticky='w')
        self.message_toggle = ttk.Button(diagnostics, text='Show', style='Link.TButton', command=self._toggle_messages)
        self.message_toggle.grid(row=0, column=1, sticky='w', padx=(10, 0))
        self.validation_label.bind('<Button-1>', lambda _e: self._toggle_messages())
        self.metrics_label = ttk.Label(diagnostics, textvariable=self.metrics, style='Muted.TLabel')
        self.metrics_label.grid(row=0, column=2, sticky='e')
        holder = ttk.Frame(diagnostics)
        holder.grid(row=1, column=0, columnspan=3, sticky='ew', pady=(6, 0))
        holder.columnconfigure(0, weight=1)
        self.message_holder = holder
        self.error_tree = ttk.Treeview(holder, columns=('part', 'message'), show='', height=3, selectmode='browse')
        self.error_tree.column('part', width=130, minwidth=85, stretch=False)
        self.error_tree.column('message', width=450, minwidth=160)
        self.error_tree.grid(row=0, column=0, sticky='ew')
        scrollbar = ttk.Scrollbar(holder, orient='vertical', command=self.error_tree.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.error_tree.configure(yscrollcommand=scrollbar.set)
        self.error_tree.tag_configure('error', foreground=COLORS['red'])
        self.error_tree.tag_configure('warning', foreground=COLORS['gold'])
        self.error_tree.bind('<<TreeviewSelect>>', self._focus_error)
        hovered = []
        self.error_tree.bind('<Motion>', lambda e: hovered.__setitem__(slice(None), [self.error_tree.identify_row(e.y)]))
        ui_kit.Tooltip(self.error_tree, lambda: ' — '.join(str(v) for v in self.error_tree.item(hovered[0], 'values') if v) if hovered and hovered[0] and self.error_tree.exists(hovered[0]) else '')
        self.messages_open = False
        self._show_message_rows(False)

    def _toggle_messages(self):
        if self.messages:
            self._show_message_rows(not self.messages_open)

    def _show_message_rows(self, visible):
        """Unfold / fold the list of check results (absent on the light test doubles of this controller)."""
        if not hasattr(self, 'message_holder'):
            return
        self.messages_open = bool(visible and self.messages)
        if self.messages_open:
            self.error_tree.configure(height=min(6, max(1, len(self.messages))))
            self.message_holder.grid()
        else:
            self.message_holder.grid_remove()
        self.message_toggle.configure(text='Hide' if self.messages_open else 'Show')
        if self.messages:
            self.message_toggle.grid()
        else:
            self.message_toggle.grid_remove()

    def _update_library_button(self):
        text = getattr(self, 'library_button_text', None)
        if text is None:
            return
        library = self.library or {}
        technology = library.get('technology')
        if isinstance(technology, dict):
            technology = technology.get('name', technology.get('library'))
        if self.context_busy:
            text.set('Reading library…')
        elif library.get('available'):
            text.set(library['name'] + ('  ·  ' + technology if isinstance(technology, str) and technology else ''))
        else:
            text.set('Choose library…')

    def _form(self, parent):
        """Form grid: label | input | unit, one parameter per line."""
        form = ttk.Frame(parent)
        form.pack(fill='x')
        form.columnconfigure(0, weight=1)
        form.columnconfigure(1, minsize=138)
        form.columnconfigure(2, minsize=26)
        form.next_row = 0
        return form

    def _heading(self, form, text):
        label = ttk.Label(form, text=text, style='Eyebrow.TLabel')
        label.grid(row=form.next_row, column=0, columnspan=3, sticky='w', pady=(0 if form.next_row == 0 else 14, 4))
        form.next_row += 1
        return label

    def _form_line(self, form, key, tab, label, widget, unit='', help='', more=None):
        """Place one input; ``help`` (a parenthesis of the label, and what ``more`` returns) goes to the hover text."""
        row = form.next_row
        form.next_row += 1
        title, _, hint = label.partition(' (')
        hint = hint.rstrip(')')
        hint = hint[:1].upper() + hint[1:] + '.' if hint else ''
        text = '  '.join(part for part in (help, hint) if part) or title
        caption = ttk.Label(form, text=title, wraplength=196, justify='left')
        caption.grid(row=row, column=0, sticky='w', padx=(0, 10), pady=3)
        widget.grid(row=row, column=1, columnspan=2 if isinstance(widget, ttk.Combobox) else 1, sticky='ew', pady=3)
        cells = [caption, widget]
        if unit:
            mark = ttk.Label(form, text=unit, style='Unit.TLabel')
            mark.grid(row=row, column=2, sticky='w', padx=(6, 0))
            cells.append(mark)
        if text:
            hover = (lambda: '\n\n'.join(part for part in (text, more()) if part)) if more else text
            ui_kit.Tooltip(caption, hover)
            ui_kit.Tooltip(widget, hover)
        self.field_widgets[key] = widget
        self.field_tabs[key] = tab
        self.field_rows[key] = cells
        return widget

    def _entry_line(self, form, key, tab, label, unit='µm', help=''):
        widget = ttk.Entry(form, textvariable=self.vars[key], width=12, justify='right')
        widget.bind('<Return>', lambda _e: self.apply_parameters())
        blank = label.partition('(blank = ')[2].rstrip(')')
        self._form_line(form, key, tab, label, widget, unit, help)
        if blank:
            ui_kit.Placeholder(widget, self.vars[key], '= ' + blank)
        return widget

    def _start_metals(self, design):
        """The draft for the check: an automatic TAP metal is left out, an automatic underpass is the default it starts
        from (``automatic_layers``)."""
        design = copy.deepcopy(design)
        for role, metal in automatic_metals(self).items():
            if role == 'tap' or not metal.start:
                design['layers'].pop(role, None)
            elif role in design['layers']:
                design['layers'][role] = metal.start
                design['automatic_layers'] = [role]
        return design

    def _with_named_metals(self, design):
        """The draft to save: automatic metals by the name of those it is drawn on, also before the check."""
        import backend
        roles = [role for role in automatic_metals(self) if role in design['layers']]
        entry = backend.LIBRARIES.get(design.get('library')) if self.dirty and roles else None
        if not entry or not entry.get('_tech'):
            return design
        started = self._start_metals(design)
        started.pop('automatic_layers', None)
        return dict(design, layers=dict(design['layers'], **backend.derive_tap_layer(started, entry, roles)['layers']))

    def _take_default_layers(self, payload):
        """The metals the check drew automatic ones with: the applied design (what is saved, generated and simulated)
        names them."""
        applied = self.applied_design or {}
        automatic = automatic_metals(self) if applied.get('model') == self.current_model else {}
        for role, metal in (payload.get('default_layers') or {}).items():
            if role in applied.get('layers', {}):
                applied['layers'][role] = metal
                if role in automatic:
                    automatic[role].take(metal)

    def _extent_line(self, form, key, tab, label, help):
        """A PGS / ring size: blank follows the coil (the entry shows the size drawn), a number is used as it is."""
        margin = 'coil edge + %g µm' % AUTO_EXTENT_MARGIN[key]
        widget = self._entry_line(form, key, tab, label, help='%s  Blank = automatic: the outer edge of the outermost '
                                  'turn + %g µm, whatever the coil becomes.  Type a number to set it yourself.'
                                  % (help, AUTO_EXTENT_MARGIN[key]))
        value = tk.BooleanVar(master=self.root, value=not str(self.vars[key].get()).strip())
        box = ttk.Checkbutton(form, text='Automatic: ' + margin, variable=value, command=lambda: self._extent_toggled(key))
        box.grid(row=form.next_row, column=0, columnspan=3, sticky='w', pady=3)
        form.next_row += 1
        ui_kit.Tooltip(box, 'On: the size follows the coil.  Off: the size stays at the number you give.')
        hint = ui_kit.Placeholder(widget, self.vars[key], lambda: self._extent_text(key))
        self.vars[key].trace_add('write', lambda *_: value.set(not str(self.vars[key].get()).strip()))
        self.extent_lines[key] = dict(box=box, value=value, hint=hint)
        return widget

    def _drawn_extent(self, key):
        """The automatic size of the coil in the preview, None when there is none for this draft."""
        design = getattr(self, 'geometry_design', None) or {}
        metrics = (self.geometry or {}).get('metrics') or {}
        if not metrics or design.get('model') != self.current_model or not self.preview_ok:
            return None
        return shield_extents({key: None}, metrics)[key]

    def _extent_text(self, key):
        value = self._drawn_extent(key)
        return 'auto' if value is None else 'auto · ' + ui_kit.pretty(value)

    def _extent_toggled(self, key):
        """The switch under a PGS / ring size: off starts from the size drawn now."""
        if self.extent_lines[key]['value'].get():
            self.vars[key].set('')
        else:
            value = self._drawn_extent(key)
            self.vars[key].set(ui_kit.pretty(FORMER_EXTENTS[key] if value is None else value))
            self.field_widgets[key].focus_set()

    def _refresh_extent_lines(self):
        for line in getattr(self, 'extent_lines', {}).values():
            line['hint'].refresh()

    def _show_field(self, key, visible):
        """Show or hide one form line (inputs that have no effect now are not shown)."""
        for cell in getattr(self, 'field_rows', {}).get(key, ()):
            cell.grid() if visible else cell.grid_remove()

    def _show_used_fields(self, pgs, ring, linked):
        """Only inputs that act on the current draft are shown."""
        if not getattr(self, 'field_rows', None):
            return
        for form, shown in ((getattr(self, 'pgs_form', None), pgs), (getattr(self, 'ring_form', None), ring)):
            if form is not None:
                form.pack(fill='x') if shown else form.pack_forget()
        self._show_field('pgs_spine_width', not self.spine_follow.get())
        for widget in (getattr(self, 'ground_heading', None), getattr(self, 'ground_checkbox', None)):
            if widget is not None:
                widget.grid() if pgs else widget.grid_remove()
        for key in ('ground_route_width', 'ground_route'):
            self._show_field(key, linked)
        active = self.active_model_roles()
        taps = any(boolean_value(self.vars[name].get()) for name in TAP_SWITCHES if name in self.vars and name in self.field_widgets)
        for name in getattr(self, 'tap_fields', ()):
            self._show_field(name, taps)
        for role in ('tap', 'secondary_tap'):
            self._show_field(role, role in active)

    def _live_toggled(self):
        if self.live_preview.get() and self.dirty:
            self._schedule_live()
        self.update_controls()

    def _schedule_live(self, delay=350):
        """Live preview: apply the draft once typing pauses."""
        if getattr(self, 'live_after', None) is not None:
            self.root.after_cancel(self.live_after)
        self.live_after = self.root.after(delay, self._live_apply)

    def _live_apply(self):
        self.live_after = None
        if self.closed or not self.live_preview.get() or not self.dirty or self.leg_mode or not (self.library or {}).get('available'):
            return
        if self.generating or self.context_busy or self.preset_busy or self.preview_busy:
            self._schedule_live(150)
            return
        self.apply_parameters()

    def generate_block_reason(self):
        """Hover text of Generate: what is missing, or what it does."""
        snapshot = self.applied_design or {}
        if self.generating:
            return 'Writing the layout.'
        if not (self.library or {}).get('available'):
            return 'Choose a target library first (top right).'
        if getattr(self, 'emx_page', None) is not None and self.emx_page.is_running:
            return 'Available again when the EM run has finished.'
        if self.context_busy or self.preview_busy:
            return 'Checking the layout.'
        if self.dirty:
            return 'Apply the edited parameters first.'
        if not self.preview_ok:
            return 'The layout has errors: see the list below the preview.'
        if (snapshot.get('library'), snapshot.get('cell')) == self.generated_target:
            return 'This cell has been generated.  Enter a new cell name to create another one.'
        if self.library.get('offline'):
            return 'Save the drawn polygons, vias and pins as JSON.  Writing a layout cell needs a Cadence library.'
        return 'Create {}/{} as an OpenAccess layout and verify it by reading it back.'.format(snapshot.get('library'), snapshot.get('cell'))

    def _fill_preset_menu(self):
        menu = self.preset_menu
        menu.delete(0, 'end')
        busy = self.preset_busy or self.generating or not self.context or self.leg_mode
        for name in self.preset_names:
            menu.add_command(label=name, state='disabled' if busy else 'normal', command=lambda n=name: self._preset_chosen(n))
        if not self.preset_names:
            menu.add_command(label='No saved presets', state='disabled')
        menu.add_separator()
        menu.add_command(label='Save current as preset…', state='disabled' if busy else 'normal', command=self._save_preset_as)

    def _preset_chosen(self, name):
        self.vars['preset'].set(name)
        self.load_preset()

    def _save_preset_as(self):
        name = simpledialog.askstring('Save preset', 'Preset name', parent=self.root, initialvalue=self.vars['preset'].get())
        if name:
            self.vars['preset_name'].set(name)
            self.save_preset()

    def emx_source(self):
        """Only an applied, validated layout can seed a frozen EMX campaign."""
        if self.context_busy or self.preview_busy or self.generating:
            raise ValueError('Wait for layout validation or generation to finish.')
        if self.dirty or not self.applied_design or not self.preview_ok or self.preview_revision != self.revision:
            raise ValueError('The Layout page has no valid, applied layout yet. Fix its inputs (or press Apply) first.')
        import backend
        source = backend.capture_generation_context(copy.deepcopy(self.applied_design),
                                                     expected_library=self.preview_library or self.library)
        from emx_adapter import port_contract
        source['port_contract'] = port_contract(self.geometry)
        source['layout_revision'] = self.preview_revision
        if getattr(self, 'ds_handoff', None) is not None:
            # DS hand-off: every candidate records it with its own digest and changed keys
            source['ds_handoff'] = copy.deepcopy(self.ds_handoff)
            source['ds_handoff_base'] = copy.deepcopy(self.ds_handoff_base)
            source['ds_given_layers'] = copy.deepcopy(getattr(self, 'ds_given_layers', None))
            source['ds_given_parameters'] = copy.deepcopy(getattr(self, 'ds_given_parameters', None))
            source['ds_given_model'] = getattr(self, 'ds_given_model', None)
            # the saved draft the model switch to the current model used (None: none), for the hand-off baseline
            import ds_handoff
            source['ds_switch_draft'] = ds_handoff.switch_baseline_draft(
                getattr(self, 'ds_import_drafts', None), getattr(self, 'ds_switch_saved', None), self.current_model)
            source['ds_given_leg_pins'] = copy.deepcopy(getattr(self, 'ds_given_leg_pins', None))
        return source

    def toggle_target(self):
        if not (self.library or {}).get('available') and not self.context_busy and not self.target_frame.winfo_manager():
            self.custom_library()        # nothing to show yet: go straight to choosing a library
            return
        self.set_target_visible(not self.target_frame.winfo_manager())

    def set_target_visible(self, visible):
        if visible:
            self.target_frame.grid()
        else:
            self.target_frame.grid_remove()

    def _workspace_selected(self, _event=None):
        if hasattr(self, 'emx_page') and self.workspace_tabs.select() == str(self.emx_page) and not self.emx_page.is_running:
            self.emx_page.refresh_source()
        if hasattr(self, 'passive_page') and self.workspace_tabs.select() == str(self.passive_page):
            self.passive_page.shown()

    def _responsive(self, event):
        if event.widget != self.root:
            return
        compact = event.width <= 1180 or event.height <= 790
        if compact == self.compact:
            return
        self.compact = compact
        self.left_panel.configure(width=380 if compact else 400)
        self.bottom_frame.configure(padding=(16, 6, 16, 8) if compact else (16, 10, 16, 12))
        self.cell_entry.configure(width=20 if compact else 28)

    def _note(self, tab, text):
        ttk.Label(self.pages[tab].content, text=text, style='Note.TLabel', wraplength=320, justify='left').pack(anchor='w', fill='x', pady=(8, 4))

    def _metal(self, form, role, tab, title, help=''):
        automatic = self.auto_metals.get(role)
        if automatic is not None and automatic.supported():
            return automatic.line(form, tab, title, help)
        return self._form_line(form, role, tab, title, ttk.Combobox(form, textvariable=self.vars[role], state='readonly', width=12), help=help)

    def _body_fields(self):
        self.field_widgets['model'] = self.model_combo
        self.field_tabs['model'] = 'body'
        self.body_content = ttk.Frame(self.pages['body'].content)
        self.body_content.pack(fill='x')
        self._render_body_fields()

    def model_structures(self, model=None):
        """Routing variants a pack model declares, as [(id, title)]."""
        result = []
        for entry in getattr(self, 'models', {}).get(model or self.current_model, {}).get('structures') or []:
            if isinstance(entry, dict) and isinstance(entry.get('id'), str):
                result.append((entry['id'], str(entry.get('title', entry['id']))))
        return result

    def _structure_value(self, model=None, saved=None):
        variants = [key for key, _title in self.model_structures(model)]
        if not variants:
            return 'layout'
        return saved if saved in variants else variants[0]

    def schema_for(self, model=None):
        definition = self.models.get(model or self.current_model, {})
        raw = definition.get('parameter_schema')
        if isinstance(raw, dict):
            schema = {name: dict(entry, name=name) for name, entry in raw.items()}
        elif isinstance(raw, list):
            schema = {entry['name']: dict(entry) for entry in raw if isinstance(entry, dict) and isinstance(entry.get('name'), str)}
        else:
            schema = {}
        labels = dict(LABELS, **(structure_rules.hook(model or self.current_model, 'gui_labels') or {}))
        keys = list(definition.get('parameters') or ()) + SHARED_KEYS
        for key in keys:
            if key in schema:
                continue
            if raw and key not in SHARED_KEYS:
                continue
            part = 'pgs' if key.startswith('pgs') else 'ring' if key.startswith('ring') else 'ground_route' if key.startswith('ground_route') else 'body'
            entry = dict(name=key, label=labels.get(key, key.replace('_', ' ').title()), part=part,
                         type='float', min=0.000001, max=5000, default=DEFAULTS.get(key))
            if key in ('pgs_shape', 'ring_shape'):
                entry.update(type='enum', options=['square', 'octagon', 'circle'] if key == 'pgs_shape' else ['square', 'octagon'])
            if key in ('pgs_connect_ring', 'pgs_enabled', 'ring_enabled'):
                entry.update(type='bool')
            if key == 'pgs_spine_width' or key in AUTO_EXTENT_MARGIN:
                entry.update(optional=True)
            schema[key] = entry
        for name, entry in schema.items():
            kind = entry.get('type') or ('int' if entry.get('integer') else 'enum' if entry.get('options') else 'bool' if isinstance(entry.get('default'), bool) else 'float')
            entry['type'] = {'boolean': 'bool', 'integer': 'int', 'number': 'float'}.get(kind, kind)
            entry['label'] = labels.get(name, entry.get('label', name.replace('_', ' ').title()))
        return schema

    def model_roles(self, model=None):
        roles = self.models.get(model or self.current_model, {}).get('layer_roles', ['body', 'crossing'])
        return list(dict.fromkeys(list(roles) + SHARED_ROLES))

    def active_model_roles(self, model=None, parameters=None):
        """Keep optional draft selections while requiring only generated metals."""
        if parameters is None:
            parameters = {}
            for name, default in tuple((switch, False) for switch in TAP_SWITCHES) + (('pgs_enabled', True),
                                  ('ring_enabled', True), ('pgs_connect_ring', False)):
                value = self.vars.get(name)
                parameters[name] = boolean_value(value.get()) if value is not None else default
            # Inputs that decide whether the geometry itself uses the TAP metal.
            for name in structure_rules.hook(model or self.current_model, 'tap_metal_inputs') or ():
                if name in self.vars and name in self.schema_for(model):
                    parameters[name] = self.vars[name].get()
        return [role for role in self.model_roles(model)
                if role_required(model or self.current_model, role, parameters)
                and shielding_role_active(role, parameters)]

    def ensure_variable(self, name, default=None, kind='float'):
        if name not in self.vars:
            self.vars[name] = (tk.BooleanVar(master=self.root, value=boolean_value(default) is True)
                               if kind == 'bool' else
                               tk.StringVar(master=self.root, value='' if default is None else str(default)))
            self.vars[name].trace_add('write', self._changed)
            if name in style_inputs():
                self.vars[name].trace_add('write', self._style_changed)

    def _render_body_fields(self):
        import flux_form
        for key in list(self.field_tabs):
            if self.field_tabs[key] == 'body' and key != 'model':
                self.field_tabs.pop(key, None)
                self.field_widgets.pop(key, None)
                getattr(self, 'field_rows', {}).pop(key, None)
        for metal in getattr(self, 'auto_metals', {}).values():
            metal.box = None
        for child in self.body_content.winfo_children():
            child.destroy()
        definition = self.models[self.current_model]
        defaults = definition.get('defaults', {})
        style = self.style_parameters()
        body_entries = [(name, entry) for name, entry in self.schema_for().items()
                        if name not in SHARED_KEYS and field_applies(entry, style)]
        self.rendered_fields = tuple(name for name, unused in body_entries)
        role_labels = {'body': 'Primary metal' if self.current_model == 'stacked_transformer' else 'Winding metal',
                       'secondary': 'Secondary metal', 'crossing': 'Underpass metal',
                       'tap': 'TAP metal' if self.current_model != 'stacked_transformer' else 'PCT metal',
                       'secondary_tap': 'SCT metal'}
        role_labels.update({key: str(value) for key, value in (definition.get('role_labels') or {}).items()})
        roles = [role for role in self.model_roles() if role not in SHARED_ROLES]
        for role in roles:
            self.ensure_variable(role, '', 'enum')
        form = self._form(self.body_content)
        self.tap_fields = []
        self.style_note = None

        def group_of(name):
            return 'tap' if name in TAP_SWITCHES else flux_form.GROUP_OF.get(name, 'body')

        def add(name, entry):
            kind = entry.get('type', 'float')
            self.ensure_variable(name, defaults.get(name, entry.get('default')), kind)
            help_text = FIELD_HELP.get(name, '')
            label = entry.get('label', LABELS.get(name, name))
            if kind == 'enum':
                widget = ui_kit.ChoiceBox(form, self.vars[name], values=self.enum_choices(name, entry, style), width=12)
                self._form_line(form, name, 'body', label, widget, help=help_text,
                                more=(lambda values=tuple(entry.get('options', ())): self.unavailable_text(values)) if name in style_fields(self.current_model) else None)
            elif kind == 'bool':
                widget = ttk.Checkbutton(form, variable=self.vars[name], text=label.replace('Add ', '').replace('Include ', '')[:1].upper() +
                                         label.replace('Add ', '').replace('Include ', '')[1:])
                widget.grid(row=form.next_row, column=0, columnspan=3, sticky='w', pady=2)
                form.next_row += 1
                self.field_widgets[name], self.field_tabs[name], self.field_rows[name] = widget, 'body', [widget]
                if help_text:
                    ui_kit.Tooltip(widget, help_text)
            else:
                limits = 'Allowed: {} to {}{}.'.format(entry.get('min', 0), entry.get('max', 5000), ' µm' if entry.get('unit') == 'um' else '')
                self._entry_line(form, name, 'body', label, {'um': 'µm', 'turns': ''}.get(entry.get('unit'), entry.get('unit', '')),
                                 ' '.join(part for part in (help_text, limits) if part))

        self.structure_buttons = []
        variants = self.model_structures()
        if variants:
            self.vars['structure'].set(self._structure_value(saved=self.vars['structure'].get()))
            self._heading(form, 'Lead mode')
            for key, title in variants:
                button = ttk.Radiobutton(form, text=title, value=key, variable=self.vars['structure'])
                button.grid(row=form.next_row, column=0, columnspan=3, sticky='w', pady=2)
                form.next_row += 1
                self.structure_buttons.append(button)

        for group, title in (('body', 'Geometry'), ('legs', 'Terminal leads'), ('metals', 'Metals'), ('tap', 'Center tap'), ('advanced', 'Rule checking')):
            if group == 'metals':
                self._heading(form, title)
                for role in roles:
                    if role not in ('tap', 'secondary_tap'):
                        self._metal(form, role, 'body', role_labels.get(role, role.replace('_', ' ').title()), ROLE_HELP.get(role, ''))
                continue
            members = [(name, entry) for name, entry in body_entries if group_of(name) == group]
            if not members:
                continue
            self._heading(form, title)
            for name, entry in members:
                add(name, entry)
                if group == 'tap' and name not in TAP_SWITCHES:
                    self.tap_fields.append(name)
            if group == 'body' and structure_rules.hook(self.current_model, 'style_note') is not None:
                self.style_note = ttk.Label(form, style='Note.TLabel', wraplength=330, justify='left')
                self.style_note.grid(row=form.next_row, column=0, columnspan=3, sticky='w', pady=(4, 0))
                form.next_row += 1
                self._show_style_note(style)
            if group == 'tap':
                for role in roles:
                    if role in ('tap', 'secondary_tap'):
                        self._metal(form, role, 'body', role_labels.get(role, role.replace('_', ' ').title()),
                                    ROLE_HELP.get(role, ''))
        self.model_selection.set(definition.get('title', self.current_model))
        self.pages['body'].canvas.yview_moveto(0)

    def style_parameters(self):
        """Current draft values deciding which style parameters/options apply (style_inputs)."""
        values = {}
        fields = style_fields(self.current_model)
        for name in style_inputs(self.current_model):
            variable = self.vars.get(name)
            if variable is None:
                continue
            raw = str(variable.get()).strip()
            try:
                values[name] = float(raw) if name not in fields else raw
            except ValueError:
                values[name] = raw
        for name, value in inferred_values(self.current_model, values).items():
            if not values.get(name):
                values[name] = value
        return values

    def enum_choices(self, name, entry, style=None):
        """Selectable values: infeasible style options are left out (reason in the note)."""
        options = list(entry.get('options', []))
        if name not in style_fields(self.current_model):
            return options
        style = self.style_parameters() if style is None else style
        current = str(self.vars[name].get()) if name in self.vars else ''
        if name == 'winding_style':
            choices = list(entry.get('new_options', options))
        else:
            choices = [value for value in options
                       if option_issue(self.current_model, dict(style, **{name: value})) is None]
        if current in options and current not in choices:
            choices.append(current)
        return choices

    def style_note_text(self, style=None):
        """Unavailable style options for the current inputs, with reason codes (hook style_note)."""
        note = structure_rules.hook(self.current_model, 'style_note')
        if note is None:
            return ''
        return note(self.style_parameters() if style is None else style)

    def _show_style_note(self, style=None):
        """Notes about the drawn style; why other options are missing is in the hover text of their lists."""
        text = '\n'.join(line for line in self.style_note_text(style).splitlines() if ' unavailable: ' not in line)
        self.style_note.configure(text=text)
        self.style_note.grid() if text else self.style_note.grid_remove()

    def unavailable_text(self, values):
        """Hover text: options of one list that the current inputs rule out, and why."""
        lines = []
        for line in self.style_note_text().splitlines():
            option, mark, reason = line.partition(' unavailable: ')
            if mark and option in values:
                reason = reason.partition(' (')[2].rstrip('.)') or reason
                lines.append('Not possible now: {} — {}.'.format(ui_kit.pretty(option), reason))
        return '\n'.join(lines)

    def _style_changed(self, *_args):
        target_rule = structure_rules.hook(self.current_model, 'style_target')
        if target_rule is not None and not self.suspended and not getattr(self, 'style_fallback', False):
            # Inputs that make the selected style option infeasible fall back to
            # the one the structure implies; the user's own choice is restored as
            # soon as it is feasible again.  Reasons are in the note.
            style = self.style_parameters()
            names = tuple(structure_rules.hook(self.current_model, 'fallback_fields') or ())
            requested = getattr(self, 'requested_style', {})
            for name in names:
                if name in self.vars and style.get(name) != getattr(self, 'fallback_values', {}).get(name):
                    requested[name] = style.get(name)
            self.requested_style = requested
            wanted = dict(style, **{key: value for key, value in requested.items() if value})
            target = target_rule(style, wanted)
            if target:
                self.style_fallback = True
                try:
                    self.fallback_values = {}
                    for name in names:
                        if name in self.vars and target.get(name) and self.vars[name].get() != target[name]:
                            self.vars[name].set(target[name])
                        if name in self.vars and target.get(name) != requested.get(name):
                            self.fallback_values[name] = target.get(name)
                finally:
                    self.style_fallback = False
        if getattr(self, 'style_refresh', None) is None and not self.closed:
            self.style_refresh = self.root.after_idle(self.refresh_style_controls)

    def refresh_style_controls(self):
        """Update option lists and the note; re-render only when the visible parameters change."""
        self.style_refresh = None
        if self.closed or not style_fields(self.current_model):
            return
        style = self.style_parameters()
        visible = tuple(name for name, entry in self.schema_for().items()
                        if name not in SHARED_KEYS and field_applies(entry, style))
        if visible != getattr(self, 'rendered_fields', None):
            # The rebuilt metal comboboxes start empty: refill them with the
            # library metals and restore the enable state at once.
            self._render_body_fields()
            self._configure_layer_choices()
            self.update_controls()
            return
        schema = self.schema_for()
        for name in style_fields(self.current_model):
            widget = self.field_widgets.get(name)
            if isinstance(widget, ttk.Combobox) and name in schema:
                widget.configure(values=self.enum_choices(name, schema[name], style))
        if getattr(self, 'style_note', None) is not None:
            self._show_style_note(style)

    def _save_body_draft(self):
        self.body_drafts[self.current_model] = dict(
            parameters={key: self.vars[key].get() for key in self.schema_for() if key not in SHARED_KEYS and key in self.vars},
            layers={role: self.vars[role].get() for role in self.model_roles() if role not in SHARED_ROLES},
            library=self.vars['library'].get(), provenance=library_provenance(self.library),
            structure=self.vars['structure'].get(), leg_pins=copy.deepcopy(getattr(self, 'leg_pins_draft', None)),
            automatic={role: metal.start for role, metal in automatic_metals(self).items()})

    def _model_selected(self, _event=None):
        selected = next((key for key, definition in self.models.items() if definition.get('title') == self.model_selection.get()), None)
        if selected:
            self.switch_model(selected)

    def switch_model(self, model, mark_dirty=True):
        if model not in self.models or model == self.current_model:
            return
        import backend
        self.exit_leg_mode()
        self._save_body_draft()
        was_suspended = self.suspended
        self.suspended = True
        try:
            if 'cell' in self.vars and self.vars['cell'].get() == start_cell_name(self.current_model):
                self.vars['cell'].set(start_cell_name(model))
            self.current_model = model
            self.vars['model'].set(model)
            self._render_body_fields()
            saved = self.body_drafts.get(model)
            # Leg pins belong to one model's draft; never carry them across models.
            self.leg_pins_draft = copy.deepcopy(saved.get('leg_pins')) if saved else None
            defaults = self.models[model].get('defaults', {})
            for name, entry in self.schema_for().items():
                if name in SHARED_KEYS:
                    continue
                value = backend.switch_value(saved['parameters'] if saved else None, defaults, name, entry)
                # Fields the selected style does not render yet still need their variable (later style changes).
                self.ensure_variable(name, entry.get('default'), entry.get('type', 'float'))
                self.vars[name].set('' if value is None else value)
            self.vars['structure'].set(self._structure_value(model, saved.get('structure') if saved else None))
            same_library = saved and saved.get('provenance') == library_provenance(self.library)
            # what this switch took from the saved draft (the hand-off baseline replays it)
            if not hasattr(self, 'ds_switch_saved'):
                self.ds_switch_saved = {}
            self.ds_switch_saved[model] = None if not saved else dict(
                parameters=copy.deepcopy(saved.get('parameters')),
                layers=copy.deepcopy(saved.get('layers')) if same_library else {})
            for role in self.model_roles():
                if role in SHARED_ROLES:
                    continue
                desired = saved.get('layers', {}).get(role) if same_library else None
                self.vars[role].set(self._preferred_layer(role, desired, prefer_defaults=True))
            for role, metal in getattr(self, 'auto_metals', {}).items():
                kept = (saved.get('automatic') or {}) if same_library else None
                metal.set_auto(kept is None or role in kept)
                if kept and kept.get(role):
                    metal.start = kept[role]
            self._configure_layer_choices()
            self.requested_style, self.fallback_values = {}, {}
        finally:
            self.suspended = was_suspended
        if mark_dirty:
            self.invalidate()

    def _pgs_fields(self):
        content = self.pages['pgs'].content
        self.pgs_checkbox = ttk.Checkbutton(content, text='Patterned ground shield below the coil', variable=self.vars['pgs_enabled'])
        self.pgs_checkbox.pack(anchor='w', pady=(0, 10))
        form = self._form(content)
        self.pgs_form = form
        self._heading(form, 'Shape')
        shapes = ui_kit.ChoiceBox(form, self.vars['pgs_shape'], values=('octagon', 'square', 'circle'), width=12)
        self._form_line(form, 'pgs_shape', 'pgs', 'Outline', shapes)
        self._extent_line(form, 'pgs_extent', 'pgs', 'Radius / half-size', 'Distance from the coil centre to the shield edge.')
        self._entry_line(form, 'pgs_width', 'pgs', 'Finger width', help='Finger ends are drawn on a 0.1 µm grid.')
        self._entry_line(form, 'pgs_spacing', 'pgs', 'Finger gap', help='Edge-to-edge distance of neighbouring fingers.')
        self.spine_checkbox = ttk.Checkbutton(form, text='Spines as wide as the fingers', variable=self.spine_follow, command=self._spine_changed)
        self.spine_checkbox.grid(row=form.next_row, column=0, columnspan=3, sticky='w', pady=3)
        form.next_row += 1
        self._entry_line(form, 'pgs_spine_width', 'pgs', 'Spine width', help='Width of the four diagonal spines.')
        self._heading(form, 'Metal')
        self._metal(form, 'pgs', 'pgs', 'Shield metal', 'Must lie below the winding and underpass metals.')
        self.pgs_shape_buttons = [shapes]

    def _spine_changed(self):
        if self.spine_follow.get():
            self.vars['pgs_spine_width'].set('')
        elif not self.vars['pgs_spine_width'].get():
            self.vars['pgs_spine_width'].set(self.vars['pgs_width'].get())
        self.invalidate()
        self.update_controls()

    def _ring_fields(self):
        content = self.pages['ring'].content
        self.ring_checkbox = ttk.Checkbutton(content, text='Ground ring around the coil', variable=self.vars['ring_enabled'])
        self.ring_checkbox.pack(anchor='w', pady=(0, 10))
        form = self._form(content)
        self.ring_form = form
        self._heading(form, 'Shape')
        shapes = ui_kit.ChoiceBox(form, self.vars['ring_shape'], values=('square', 'octagon'), width=12)
        self._form_line(form, 'ring_shape', 'ring', 'Outline', shapes)
        self._extent_line(form, 'ring_extent', 'ring', 'Inner half-size', 'Distance from the coil centre to the inner ring edge.')
        self._entry_line(form, 'ring_width', 'ring', 'Ring width')
        self._heading(form, 'Metal')
        self._metal(form, 'ring', 'ring', 'Ring metal')
        self.ground_heading = self._heading(form, 'Shield connection')
        self.ground_checkbox = ttk.Checkbutton(form, text='Connect the shield to the ring', variable=self.vars['pgs_connect_ring'])
        self.ground_checkbox.grid(row=form.next_row, column=0, columnspan=3, sticky='w', pady=3)
        form.next_row += 1
        ui_kit.Tooltip(self.ground_checkbox, 'Off: the shield and the ring have separate ground pins, joined in the parent layout.')
        self._entry_line(form, 'ground_route_width', 'ring', 'Connection width')
        self._metal(form, 'ground_route', 'ring', 'Connection metal')
        self.ring_shape_buttons = [shapes]

    def _worker(self):
        while True:
            task = self.tasks.get()
            if task is None:
                return
            task_id, kind, revision, args = task
            if kind == 'preview' and revision != self.revision:
                self.results.put((task_id, kind, revision, True, {'skipped': True}))
                continue
            try:
                import backend
                calls = {'context': backend.load_context, 'library': backend.register_library,
                         'technology': backend.load_technology_file,
                         'preview': preview_with_legs, 'generate': backend.generate,
                         'save_preset': backend.save_preset, 'load_preset': backend.load_preset,
                         'presets': backend.preset_list}
                payload = calls[kind](*args)
                self.results.put((task_id, kind, revision, True, payload))
            except Exception as exc:
                self.results.put((task_id, kind, revision, False, str(exc)))

    def submit(self, kind, *args):
        self.task_id += 1
        if kind in ('context', 'library', 'technology'):
            self.library_request, self.library_error = (kind, args), ''
        self.tasks.put((self.task_id, kind, self.revision, args))
        return self.task_id

    def _poll(self):
        if self.closed:
            return
        emx_page = getattr(self, 'emx_page', None)
        campaign_running = bool(emx_page and emx_page.is_running)
        if campaign_running != getattr(self, '_last_campaign_running', False):
            self._last_campaign_running = campaign_running
            self.update_controls()
        held = self._library_queue() if self.context_busy else ''
        if held != self._queue_shown:
            self._queue_shown = held
            self.schedule_redraw()
        try:
            for _ in range(20):
                try:
                    task_id, kind, revision, ok, payload = self.results.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._result(task_id, kind, revision, ok, payload)
                except Exception as exc:
                    self._callback_error(type(exc), exc, exc.__traceback__)
        finally:
            if not self.closed:
                self.root.after(60, self._poll)

    def _ensure_models(self):
        """Install the structure list the library context brings; when none arrived (no
        library found), the model catalog -- local, needs no library -- is installed on first need."""
        if getattr(self, 'models_loaded', False):
            return
        import backend
        try:
            self._install_models({'models': backend.models(), 'structure_packs': backend.structure_pack_report()})
        except Exception:                       # noqa: BLE001 - the start-up list stays
            pass

    def _install_models(self, context):
        self.pack_warnings = [dict(part='library', fields=[], code='structure_pack_failed',
                                   message='Structure pack %s was not loaded: %s' % (entry.get('name'), entry['error']))
                              for entry in context.get('structure_packs') or [] if entry.get('error')]
        definitions = context.get('models', [])
        if definitions:
            self.models = {entry['id']: entry for entry in definitions[:20]
                           if isinstance(entry, dict) and isinstance(entry.get('id'), str)}
            self.models_loaded = True
        if self.current_model not in self.models:
            self.current_model = next(iter(self.models))
            self.vars['model'].set(self.current_model)
        was_suspended = self.suspended
        self.suspended = True
        try:
            for name, entry in self.schema_for().items():
                self.ensure_variable(name, entry.get('default'), entry.get('type', 'float'))
            self.model_combo.configure(values=[definition.get('title', model) for model, definition in self.models.items()])
            self._render_body_fields()
        finally:
            self.suspended = was_suspended

    def _result(self, task_id, kind, revision, ok, payload):
        if kind == 'preview' and (revision != self.revision or task_id != self.preview_task):
            if task_id == self.preview_task:
                self.preview_busy = False
                self._flush_leg_preview()
                self.update_controls()
            return
        if kind == 'technology':                          # a library whose technology comes from a file
            kind = 'library'
        if kind in ('context', 'library'):
            self.context_busy = False
            self.library_error = '' if ok else str(payload)
            if not ok and kind == 'context' and not self.library and str(payload).startswith(
                    (runtime_config.NO_WORKSPACE, runtime_config.NO_LIBRARIES.split('{')[0])):
                # started outside a workspace, or in one without a design library: nothing is wrong, one has to be chosen
                self.library_error = ''
                self._ensure_models()
                self.connection.set('No library yet')
                self.status.set('Choose a library to start.')
                self.runtime_info.set(str(payload))
                self.render_messages([])
                self.schedule_redraw()
            elif not ok:
                self._ensure_models()
                self.connection.set('Library identification incomplete')
                self.status.set('Library identification failed: ' + str(payload))
                self.runtime_info.set('Runtime: automatic identification failed. Check flux_config.sh if a path override is needed.')
                self.render_messages([dict(part='library', message=str(payload), fields=[])])
            else:
                if kind == 'context':
                    if not isinstance(payload, dict) or not isinstance(payload.get('libraries'), list):
                        raise ValueError('Incompatible library context response.')
                    previous = self.vars['library'].get()
                    self.bound_library = None
                    self.library_combo.configure(state='readonly')
                    self.context = payload
                    self._show_runtime(payload.get('runtime'))
                    self._install_models(payload)
                    candidates = payload['libraries']
                    self.library_combo.configure(values=[lib['name'] for lib in candidates])
                    preferred = previous or payload.get('selected_library') or (self.source_context or {}).get('library')
                    selected = next((lib for lib in candidates if lib['name'] == preferred), None)
                    selected = selected or next((lib for lib in candidates if lib.get('available')), None)
                    if selected:
                        self.configure_library(selected['name'], apply_defaults=not previous)
                    if not previous and self.source_context:
                        source_cell = self.source_context.get('cell', '')
                        if source_cell:
                            self.vars['cell'].set(source_cell[:70] + '_generated')
                    self.render_presets(payload.get('presets', []))
                else:
                    entry = payload.get('library', payload) if isinstance(payload, dict) else payload
                    if not isinstance(entry, dict) or not entry.get('name'):
                        raise ValueError('Incompatible library load response.')
                    if not self.context:
                        self.context = {'libraries': [], 'defaults': {}}
                    catalog = payload.get('libraries') if isinstance(payload, dict) else None
                    if isinstance(catalog, list):
                        self.context['libraries'] = catalog
                    else:
                        self.context['libraries'] = [lib for lib in self.context['libraries'] if lib['name'] != entry['name']] + [entry]
                    if entry.get('runtime'):
                        self.context['runtime'] = entry['runtime']
                        self._show_runtime(entry['runtime'])
                    self.library_combo.configure(values=[lib['name'] for lib in self.context['libraries']])
                    self._ensure_models()
                    if not (self.context or {}).get('presets'):
                        try:
                            import backend
                            self.render_presets(backend.preset_list())
                        except Exception:             # noqa: BLE001 - presets are optional here
                            pass
                    # the start-up values are only placeholders: an untouched form gets the defaults of the model
                    untouched = not self.library and not getattr(self, 'pending_design', None) and all(
                        str(self.vars[name].get()) == value for name, value in self._startup_draft.items())
                    self.configure_library(entry['name'], apply_defaults=untouched, desired_layers=entry.get('model_default_layers', {}).get(self.current_model) or entry.get('default_layers'))
                    if entry.get('available'):
                        self._lock_library(entry)
                available = self.library and self.library.get('available')
                self.connection.set('Technology file' if available and self.library.get('offline') else
                                    'PDK connected' if available else 'No usable design PDK')
                self.invalidate()
                if available:
                    self.status.set('Library loaded.')
                    if self.library.get('workspace') and self.library.get('cds_lib'):
                        site_detect.remember(self.library['workspace'], self.library['cds_lib'], self.library['name'])
                    if getattr(self, 'pending_design', None):
                        # --design FILE given before a library / technology was bound: apply it now
                        pending, self.pending_design = self.pending_design, None
                        if self.load_design_file(pending, at_start=True) is None and not self.pending_design:
                            self.pending_design = pending      # not applied: keep it for the next library / retry
                else:
                    detail = (self.library or {}).get('error') or 'Load a mapped design library with an attached PDK.'
                    self.status.set(detail)
                    self.render_messages([dict(part='library', message=detail, fields=['library'])])
        elif kind == 'preview':
            self.preview_busy = False
            if not ok:
                self.preview_ok = False
                self.preview_errors = [dict(part='system', message=str(payload), fields=[])]
                self.preview_state.set('Applied validation failed')
                self.render_messages(self.preview_errors)
                self.status.set('Preview failed: ' + str(payload))
            elif not payload.get('skipped'):
                errors = normalize_messages(payload.get('errors'))
                warnings = normalize_messages(payload.get('warnings'))
                geometry = payload.get('geometry')
                TransformerApp._take_default_layers(self, payload)
                self.preview_ok = payload.get('ok') is True and not errors
                self.preview_revision = revision
                if geometry and geometry.get('polygons') and self._bounds_valid(geometry.get('bounds')):
                    old_bounds = self.geometry.get('bounds') if self.geometry else None
                    self.geometry = geometry
                    self.geometry_design = copy.deepcopy(self.applied_design)
                    self.preview_library = next((lib for lib in self.context['libraries'] if lib['name'] == self.applied_design['library']), None)
                    self.push_3d()
                    self.refresh_legend()
                    if old_bounds != geometry['bounds'] or self.view is None:
                        self.fit_view()
                    self.update_metrics()
                elif self.preview_ok:
                    self.preview_ok = False
                    errors.append(dict(part='system', message='The generator returned no displayable geometry.', fields=[]))
                self.preview_errors = errors
                self._refresh_extent_lines()
                self._install_leg_info(payload)
                self.preview_state.set('Validated applied design' if self.preview_ok else 'Applied validation failed')
                self.render_messages(errors, warnings)
                leg_errors = [error for error in errors if error.get('code', '').startswith('leg_pin_')]
                if self.dirty:
                    self.status.set('The preview is older than your edits. Press Apply to update it.')
                elif getattr(self, 'leg_mode', False) and leg_errors:
                    self.status.set('Leg pin layout rejected: {} Fix it in the list or restore defaults.'.format(leg_errors[0]['message']))
                elif any(error.get('code') == 'leg_pin_unknown_leg' for error in leg_errors):
                    self.status.set('Some leg pins refer to legs this layout no longer has. Open Leg pins to fix them, '
                                    'or select Restore default pins.')
                elif leg_errors:
                    self.status.set('Leg pin layout rejected: {} Open Leg pins to fix it, or select Restore default pins.'.format(leg_errors[0]['message']))
                elif self.preview_ok:
                    self.status.set(getattr(self, 'kept_status', '') or 'Ready to generate {}/{}.'.format(self.applied_design['library'], self.applied_design['cell']))
                else:
                    self.status.set('Adjust the inputs named below the preview. Select a line to jump to its input.')
            self.schedule_redraw()
        elif kind == 'generate':
            self.generating = False
            if ok and isinstance(payload, dict) and payload.get('ok') is True:
                self.preview_ok = True
                self.preview_revision = revision
                library = payload.get('library', self.applied_design['library'])
                cell = payload.get('cell', self.applied_design['cell'])
                self.status.set('Generated {}/{}. Enter a new cell name to generate another one.'.format(library, cell))
                self.generated_target = (library, cell)
                self.preview_state.set('Generated · Validated')
                self.last_job = str(payload.get('report') or '')
                self.render_messages([], normalize_messages(payload.get('warnings')))
                self.schedule_redraw()
            else:
                errors = normalize_messages(payload.get('errors')) if ok and isinstance(payload, dict) else []
                errors = errors or [dict(part='system', message=str(payload), fields=[])]
                self.preview_ok = False
                self.status.set('Generation failed. See the messages below the preview and check the target cell in Virtuoso.')
                self.render_messages(errors)
            if self.close_pending:
                self.close()
                return
        elif kind in ('save_preset', 'load_preset', 'presets'):
            self.preset_busy = False
            if not ok:
                self.status.set('Preset operation failed: ' + str(payload))
            elif kind == 'load_preset':
                try:
                    self.apply_design(payload)
                    self.status.set('Preset loaded.')
                except ValueError as exc:
                    self.status.set('Incompatible preset: ' + str(exc))
            elif kind == 'save_preset':
                self.status.set('Saved preset: ' + self.vars['preset_name'].get().strip())
                if isinstance(payload, dict) and isinstance(payload.get('presets'), list):
                    self.render_presets(payload['presets'])
                else:
                    self.submit('presets')
            else:
                self.render_presets(payload.get('presets', []) if isinstance(payload, dict) else payload)
        if self.close_pending and kind in ('context', 'library'):
            self.close()
            return
        self.update_controls()

    def startup_library(self):
        """First load: ``TFGEN_LIBRARY`` (with TFGEN_CDS_LIB / TFGEN_WORKSPACE) binds that library without a dialog;
        an unknown name or unreadable mapping is reported and the library dialog opens.  A Virtuoso menu launch
        (source context) loads the library of that layout, a plain start goes to ``offer_libraries``."""
        if not self.source_context and os.environ.get(workspace_library.ENV_LIBRARY, '').strip():
            try:
                found = workspace_library.environment_binding(
                    default_workspace=runtime_config._workspace(os.environ.get('TFGEN_LAUNCH_CWD') or os.getcwd()))
            except ValueError as exc:
                message = 'Workspace library from the environment: {}'.format(exc)
                self.status.set(message)
                self.connection.set('Select a workspace library')
                self.render_messages([dict(part='library', message=message, fields=['library'])])
                messagebox.showerror('Workspace library', message + '\n\nSelect the library in the next dialog.', parent=self.root)
                self.custom_library(preselect=os.environ.get('TFGEN_CDS_LIB') or os.environ.get('TFGEN_WORKSPACE') or None)
                return
            self.bind_workspace_library(found['library'], found['workspace'], found['cds_lib'])
            return
        self.load_context()

    def offer_libraries(self):
        """Plain start: list the libraries of the workspace cds.lib from its text and load one of them (the last used or
        the only writable one), else ask.  Only the chosen library is opened in Virtuoso, so the others may be many,
        missing, locked or of other PDKs."""
        self._ensure_models()
        named = os.environ.get('TFGEN_CDS_LIB', '').strip()
        folder = (runtime_config._workspace(os.environ.get('TFGEN_WORKSPACE')) or
                  runtime_config._workspace(os.environ.get('TFGEN_LAUNCH_CWD') or os.getcwd()) or
                  runtime_config._workspace(ROOT.parent))
        if named:
            mapping = runtime_config.resolve_mapping(folder or os.getcwd(), named)
            folder = folder or mapping.parent
        elif not folder:
            running = [path for path, source in site_detect.workspaces() if source == 'open in Virtuoso']
            folder = Path(running[0]).parent if running else None
        if not folder:
            # started outside a workspace: nothing is wrong, one has to be chosen
            self.connection.set('No library yet')
            self.status.set('Choose a library to start.')
            self.runtime_info.set(runtime_config.NO_WORKSPACE + ' Choose Load library, or start Flux in the workspace folder.')
            self.schedule_redraw()
            return
        if not named:
            mapping = folder / 'cds.lib'
        self.connection.set('Select a workspace library')
        self.status.set('Choose the library the layouts are written to.')
        try:
            choices, _warnings = workspace_library.library_choices(mapping)
        except (OSError, ValueError):
            self.custom_library(preselect=str(mapping))      # the dialog says what is wrong with the file
            return
        self.offered_libraries = (str(folder), str(mapping))
        self.library_combo.configure(values=[row['name'] for row in choices if row['readable']], state='readonly')
        name = workspace_library.start_library(mapping, choices, site_detect.recent())
        if name:
            self.bind_workspace_library(name, *self.offered_libraries)
        else:
            self.custom_library(preselect=str(mapping))

    def bind_workspace_library(self, name, workspace, cds_lib):
        """Load one existing library of a workspace and lock the session to it (``backend.register_library``)."""
        if self.context_busy or self.generating or self.preset_busy:
            return False
        self.context_busy = True
        self.preview_ok = False
        self.bound_request = (name, str(workspace), str(cds_lib))
        self.connection.set('Identifying the workspace library and its technology...')
        self.status.set('Loading library {} and its attached technology...'.format(name))
        self.submit('library', name, str(workspace), str(cds_lib))
        self.update_controls()
        return True

    def open_technology(self, path=None):
        """Work without Cadence: the metals and rules come from a technology file."""
        if self.context_busy or self.generating or self.preset_busy:
            return
        path = path or filedialog.askopenfilename(parent=self.root, title='Open a technology file',
                                                  filetypes=[('Technology file', '*.json'), ('All files', '*')])
        if not path:
            return
        self.context_busy = True
        self.preview_ok = False
        self.bound_request = self.bound_library = None
        self.connection.set('Reading the technology file...')
        self.status.set('Reading {}...'.format(Path(path).name))
        self.submit('technology', str(path))
        self.update_controls()

    def open_example(self):
        self.open_technology(ROOT / 'examples' / 'generic_technology.json')

    def _export_geometry(self, design):
        """Generate for a technology file: there is no library to write to, so the drawn geometry is saved as JSON."""
        path = filedialog.asksaveasfilename(parent=self.root, title='Save the layout geometry', defaultextension='.json',
                                            initialfile=design['cell'] + '.layout.json', filetypes=[('Layout geometry', '*.json')])
        if not path:
            return
        import backend
        try:
            Path(path).write_text(json.dumps(backend.preview(design), indent=2, allow_nan=False) + '\n', encoding='utf-8')
            self.status.set('Layout geometry saved: {}.'.format(Path(path).name))
        except (OSError, ValueError) as exc:
            self.status.set('The layout geometry was not saved: {}'.format(exc))

    def _lock_library(self, entry):
        """The session is bound to ``entry``: it is the only target, its technology gives every metal."""
        self.bound_library = entry['name']
        self.library_combo.configure(values=[entry['name']], state='disabled')

    def load_context(self):
        if self.context_busy or self.generating or self.preset_busy:
            return
        if self.bound_library and self.bound_request:
            self.bind_workspace_library(*self.bound_request)       # reload the bound library, not the whole mapping
            return
        if not self.source_context:
            self.offer_libraries()
            return
        self.context_busy = True
        self.connection.set('Identifying libraries and PDKs...')
        self.status.set('Reading actual workspace, metals and native via rules. Typically about 20 seconds.')
        self.submit('context', self.source_context)
        self.update_controls()

    def _show_runtime(self, snapshot):
        if not isinstance(snapshot, dict):
            return
        text = 'Runtime: {}  ·  {}  ·  user {}'.format(
            snapshot.get('source', 'automatically identified'), snapshot.get('virtuoso', 'Cadence'),
            snapshot.get('user', 'current user'))
        warnings = [w for w in (snapshot.get('warnings') or []) if isinstance(w, str)]
        if warnings:
            text += '  ·  {} warning(s): {}{}'.format(len(warnings), warnings[0][:160],
                                                      ' (+{} more)'.format(len(warnings) - 1) if len(warnings) > 1 else '')
        self.runtime_info.set(text)

    def _configure_layer_choices(self):
        layers = sorted((self.library or {}).get('layers', []), key=lambda layer: layer.get('order', 0))
        names = list(dict.fromkeys(layer['name'] for layer in layers if isinstance(layer.get('name'), str) and layer['name']))
        for role in self.model_roles():
            if role in self.field_widgets:
                self.field_widgets[role].configure(values=names)
            if role in self.vars and self.vars[role].get() not in names:
                self.vars[role].set(self._preferred_layer(role))

    def _preferred_layer(self, role, desired=None, prefer_defaults=False):
        import backend
        current = self.vars[role].get() if role in self.vars else None
        used = {self.vars[key].get() for key in ('body', 'secondary', 'crossing', 'pgs') if key in self.vars}
        return backend.preferred_layer(self.library, self.current_model, role, desired, current, used, prefer_defaults)

    def _library_warnings(self):
        return normalize_messages((self.library or {}).get('warnings'), part='technology')

    def _show_library_warnings(self):
        warnings = self._library_warnings()
        self.render_messages([], warnings)
        provenance = library_provenance(self.library)
        if not warnings or not (self.library or {}).get('available') or provenance in self.warned_library_provenances:
            return
        self.warned_library_provenances.add(provenance)
        # not modal: a hand-off or a library load must not stop at a dialog (the full text is in Validation results)
        self.library_warning_notices = getattr(self, 'library_warning_notices', 0) + 1
        self.library_warning_text = ('PDK rule warnings ({}): {} Drawing and Generate remain available; the warnings are '
                                     'listed below the preview. Check the generated layout with the target PDK '
                                     'rules.'.format(len(warnings), warnings[0]['message']))
        self.status.set(self.library_warning_text)

    def configure_library(self, name, apply_defaults=False, desired_layers=None):
        if not self.context:
            return
        self.library = next((lib for lib in self.context['libraries'] if lib['name'] == name), None)
        if not self.library:
            return
        was_suspended = self.suspended
        self.suspended = True
        try:
            self.vars['library'].set(name)
            for metal in getattr(self, 'auto_metals', {}).values() if apply_defaults else ():
                metal.auto.set(True)
            local = self.library.get('defaults', {})
            defaults = dict(self.context.get('defaults', {}))
            defaults.update(local.get('parameters', local))
            defaults.update(self.models[self.current_model].get('defaults', {}))
            choices = desired_layers or self.library.get('model_default_layers', {}).get(self.current_model) or self.library.get('default_layers', {})
            for role in self.model_roles():
                self.ensure_variable(role, '', 'enum')
                preferred = choices.get(role) if apply_defaults or desired_layers else self.vars[role].get()
                self.vars[role].set(self._preferred_layer(role, preferred, prefer_defaults=bool(apply_defaults or desired_layers)))
            self._configure_layer_choices()
            if apply_defaults:
                for key, entry in self.schema_for().items():
                    self.ensure_variable(key, entry.get('default'), entry.get('type', 'float'))
                    value = defaults.get(key, entry.get('default'))
                    self.vars[key].set('' if value is None else value)
                self.spine_follow.set(self.vars['pgs_spine_width'].get() == '')
            tech = self.library.get('technology') or 'Technology unavailable'
            if isinstance(tech, dict):
                tech = tech.get('name', tech.get('library', 'Attached PDK'))
            detail = '{}  ·  {} metal layers  ·  {}'.format(tech, len(self.library.get('layers', [])), self.library.get('workspace', ''))
            if self.bound_library == name or (self.bound_request and self.bound_request[0] == name):
                detail = 'Workspace library {} (locked)  ·  {}  ·  {}'.format(
                    name, workspace_library.describe_library(self.library), self.library.get('workspace', ''))
            if self.source_context:
                detail += '  ·  Source: {}/{}/{}'.format(self.source_context.get('library', ''), self.source_context.get('cell', ''), self.source_context.get('view', 'layout'))
            notice = self._emx_notice()
            if notice:
                detail += '\n' + notice
            self.library_info.set(detail)
        finally:
            self.suspended = was_suspended
        TransformerApp._update_library_button(self)
        self._show_library_warnings()
        if getattr(self, 'passive_page', None) is not None:
            self.passive_page.shown()

    def _emx_notice(self):
        """A warning line when EMX cannot run for the bound runtime (root design user, workspace not writable by the
        design user); '' when it can or when that is unknown.  Generate is unaffected."""
        runtime = (self.context or {}).get('runtime')
        if not runtime:
            return ''
        try:
            import emx_campaign
            blocker = emx_campaign.emx_blocker(runtime)
        except Exception:
            return ''
        return 'Warning: ' + blocker if blocker else ''

    def _library_changed(self, _event=None):
        name = self.vars['library'].get()
        entry = next((lib for lib in self.context['libraries'] if lib['name'] == name), None) if self.context else None
        if entry is None and getattr(self, 'offered_libraries', None):
            self.bind_workspace_library(name, *self.offered_libraries)      # listed from the cds.lib text, not read yet
            return
        choices = (entry or {}).get('model_default_layers', {}).get(self.current_model) or (entry or {}).get('default_layers')
        for metal in self.auto_metals.values():
            metal.auto.set(True)                        # the metals become the new library's defaults
        self.configure_library(name, desired_layers=choices)
        self.invalidate()

    def custom_library(self, preselect=None):
        """Load a workspace library: pick a cds.lib (or a workspace folder) in a file dialog, choose one of its
        libraries in the list, Load.  The three typed fields remain under 'Advanced'."""
        if self.context_busy or self.generating or self.preset_busy:
            return
        dialog, frame = ui_kit.window(self.root, 'Load library', 'Layout cells are written to this library')
        frame.columnconfigure(0, weight=1)
        current_workspace = (self.context or {}).get('runtime', {}).get('workspace') or (self.source_context or {}).get('workspace', '')
        state = dict(dialog=dialog, workspace=None, cds_lib=None,
                     path=tk.StringVar(), choice=tk.StringVar(), detail=tk.StringVar(value='Choose the workspace cds.lib or its folder.'))
        ttk.Label(frame, text='Workspace (cds.lib)').pack(anchor='w')
        row = ttk.Frame(frame)
        row.pack(fill='x', pady=(4, 12))
        offered = site_detect.workspaces(near=Path(__file__).resolve().parent)
        entry = ttk.Combobox(row, textvariable=state['path'], width=58, state='readonly', values=[path for path, _source in offered])
        entry.pack(side='left', fill='x', expand=True)
        entry.bind('<<ComboboxSelected>>', lambda _e: self.select_workspace_path(state['path'].get()))
        ui_kit.Tooltip(entry, '\n'.join(['Found on this machine:'] + ['{}  ({})'.format(path, source) for path, source in offered])
                       if offered else 'Workspaces used before and those open in Virtuoso are listed here.')
        ttk.Button(row, text='File…', width=7, command=lambda: self.browse_workspace_library('file')).pack(side='left', padx=(8, 0))
        ttk.Button(row, text='Folder…', width=8, command=lambda: self.browse_workspace_library('folder')).pack(side='left', padx=(6, 0))
        refresh = ttk.Button(row, text='Refresh', width=8, command=lambda: state['cds_lib'] and self.select_workspace_path(state['cds_lib']))
        refresh.pack(side='left', padx=(6, 0))
        ui_kit.Tooltip(refresh, 'Read the cds.lib again, for example after creating a library in Virtuoso.')
        ttk.Label(frame, text='Library').pack(anchor='w')
        combo = ttk.Combobox(frame, textvariable=state['choice'], state='readonly', width=48)
        combo.pack(fill='x', pady=(4, 8))
        combo.bind('<<ComboboxSelected>>', lambda _e: self._dialog_library_selected())
        ttk.Label(frame, textvariable=state['detail'], style='Muted.TLabel', wraplength=620, justify='left').pack(anchor='w', pady=(0, 12))
        # Advanced: the former typed fields
        advanced_open = tk.BooleanVar(value=False)
        advanced = ttk.Frame(frame)
        advanced.columnconfigure(1, weight=1)
        name = tk.StringVar()
        workspace = tk.StringVar(value=current_workspace)
        mapping = tk.StringVar()
        for index, (label, variable) in enumerate((('Library name', name), ('Workspace folder', workspace), ('cds.lib (blank = in the workspace)', mapping))):
            ttk.Label(advanced, text=label).grid(row=index, column=0, sticky='w', padx=(0, 12), pady=3)
            ttk.Entry(advanced, textvariable=variable, width=40).grid(row=index, column=1, sticky='ew', pady=3)
        actions = ttk.Frame(frame)

        def toggle():
            if advanced_open.get():
                advanced.pack(fill='x', before=actions, pady=(0, 8))
                load_button.configure(command=typed_load, state='normal')
            else:
                advanced.pack_forget()
                load_button.configure(command=self._dialog_load)
                load_button.configure(state='normal' if state['choice'].get() else 'disabled')
        ttk.Checkbutton(frame, text='Type the name and paths instead', variable=advanced_open, command=toggle).pack(anchor='w', pady=(0, 8))

        def typed_load():
            work = Path(workspace.get().strip()).expanduser()
            if not work.is_absolute():
                work = Path(current_workspace or Path.cwd()) / work
            work = work.resolve()
            library_mapping = Path(mapping.get().strip()).expanduser() if mapping.get().strip() else work / 'cds.lib'
            if not library_mapping.is_absolute():
                library_mapping = work / library_mapping
            library_mapping = library_mapping.resolve()
            if (not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', name.get().strip()) or
                    not workspace.get().strip() or not work.is_dir() or not library_mapping.is_file()):
                messagebox.showerror('Invalid library details', 'Enter a valid library name, an existing workspace folder and an existing library mapping file.', parent=dialog)
                return
            if self.bind_workspace_library(name.get().strip(), work, library_mapping):
                dialog.destroy()
        actions.pack(fill='x', pady=(4, 0))
        load_button = ttk.Button(actions, text='Load', style='Primary.TButton', command=self._dialog_load, state='disabled')
        load_button.pack(side='right')
        ttk.Button(actions, text='Cancel', command=dialog.destroy).pack(side='right', padx=(0, 8))
        state.update(combo=combo, load=load_button, advanced_open=advanced_open, name=name, typed_workspace=workspace, mapping=mapping,
                     typed_load=typed_load, advanced=advanced, entry=entry)
        self.library_dialog = state
        dialog.bind('<Destroy>', lambda e: setattr(self, 'library_dialog', None) if e.widget is dialog else None)
        if not preselect:
            # the mapping of the loaded library, else look for one (the folder holding Flux, Flux, the current directory)
            bound = (self.bound_request or (None, None, None))[2]
            found = bound if bound and os.path.isfile(bound) else workspace_library.discover_mapping(
                workspace_library.default_search_folders(Path(__file__).resolve().parent))
            preselect = str(found) if found else offered[0][0] if offered else None
        if preselect:
            self.select_workspace_path(preselect)
        else:
            self.library_dialog['detail'].set('No cds.lib found; choose the workspace cds.lib or its folder.')
        ui_kit.show(dialog, self.root)
        try:
            dialog.wait_visibility()
            dialog.grab_set()
        except tk.TclError:                          # closed or not viewable yet: works without the grab
            pass

    def browse_workspace_library(self, kind):
        """File dialog of the library dialog: a cds.lib file or a workspace folder."""
        initial = (self.library_dialog or {}).get('workspace') or (self.context or {}).get('runtime', {}).get('workspace') or str(Path.cwd())
        parent = (self.library_dialog or {}).get('dialog') or self.root
        if kind == 'file':
            chosen = filedialog.askopenfilename(parent=parent, title='Select the workspace cds.lib', initialdir=str(initial),
                                                filetypes=[('Library mapping files', 'cds.lib cds.lib.* cds_*.lib'), ('All files', '*')])
        else:
            chosen = filedialog.askdirectory(parent=parent, title='Select the workspace folder', initialdir=str(initial))
        if chosen:
            return self.select_workspace_path(chosen)
        return None

    def select_workspace_path(self, chosen):
        """A picked file or folder: find its cds.lib, read the libraries it defines into the list."""
        state = self.library_dialog
        if state is None:
            return None
        try:
            workspace, mapping = workspace_library.resolve_selection(chosen)
            choices, warnings = workspace_library.library_choices(mapping)
        except (OSError, ValueError) as exc:
            state['workspace'] = state['cds_lib'] = None
            state['combo'].configure(values=[])
            state['choice'].set('')
            state['detail'].set(str(exc))
            state['load'].configure(state='disabled')
            return None
        state['workspace'], state['cds_lib'] = str(workspace), str(mapping)
        state['path'].set(str(mapping))
        state['choices'] = {item['name']: item for item in choices}
        state['combo'].configure(values=[item['name'] for item in choices])
        state['choice'].set('')
        closed = sum(not item['readable'] for item in choices)
        note = '{} libraries in {}{}.'.format(len(choices), mapping, ', {} of them missing or not readable'.format(closed) if closed else '')
        if warnings:
            note += ' {} line(s) skipped: {}'.format(len(warnings), warnings[0])
        state['detail'].set(note)
        state['load'].configure(state='disabled')
        wanted = os.environ.get(workspace_library.ENV_LIBRARY, '').strip()
        if wanted not in state['choices']:                 # else the library last used from this workspace
            wanted = next((row['library'] for row in site_detect.recent()
                           if os.path.realpath(row['cds_lib']) == os.path.realpath(str(mapping))), wanted)
        if len(choices) == 1 or (wanted and wanted in state['choices']):
            state['choice'].set(wanted if wanted in state['choices'] else choices[0]['name'])
            self._dialog_library_selected()
        return str(mapping)

    def _dialog_library_selected(self):
        state = self.library_dialog
        item = (state.get('choices') or {}).get(state['choice'].get()) if state else None
        if not item:
            return
        usable = item['readable']
        state['detail'].set('{}  ·  {}{}'.format(item['name'], item['path'], '  (folder missing or not readable by this user)' if not usable else
                                             '' if item['writable'] else '  (read only: no layout can be written here)'))
        state['load'].configure(state='normal' if usable else 'disabled')

    def _dialog_load(self):
        state = self.library_dialog
        if not state or not state.get('cds_lib') or not state['choice'].get():
            return
        if self.bind_workspace_library(state['choice'].get(), state['workspace'], state['cds_lib']):
            state['dialog'].destroy()

    def collect_design(self):
        parameters = {}
        for key, entry in self.schema_for().items():
            self.ensure_variable(key, entry.get('default'), entry.get('type', 'float'))
            value = self.vars[key].get()
            kind = entry.get('type', 'float')
            raw = str(value).strip()
            if kind == 'bool':
                parameters[key] = boolean_value(value)
            elif key == 'pgs_spine_width' and (self.spine_follow.get() or not raw):
                parameters[key] = None
            elif entry.get('optional') and not raw:
                parameters[key] = None
            elif kind == 'enum':
                parameters[key] = raw
            else:
                try:
                    numeric = float(raw)
                    parameters[key] = int(numeric) if kind == 'int' and math.isfinite(numeric) and numeric.is_integer() else numeric
                except ValueError:
                    # no number: refused by local_errors (None would mean "blank" for an optional input)
                    parameters[key] = raw if entry.get('optional') else None
        design = dict(model=self.current_model, library=self.vars['library'].get(), cell=self.vars['cell'].get().strip(),
                      structure=self._structure_value(saved=self.vars['structure'].get()),
                      parameters=parameters, layers={role: self.vars[role].get() for role in self.model_roles()
                                                         if role in SHARED_ROLES or role in self.active_model_roles(parameters=parameters)})
        pins = getattr(self, 'leg_pins_draft', None)
        if pins:
            design['leg_pins'] = copy.deepcopy(pins)
        return design

    def local_errors(self, design):
        errors = []
        library = next((entry for entry in (self.context or {}).get('libraries', []) if entry['name'] == design.get('library')), None)
        if not library or not library.get('available'):
            errors.append(dict(part='library', message=(library or {}).get('error', 'Select an available target library.'), fields=['library']))
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', design.get('cell', '')):
            errors.append(dict(part='cell', message='Cell names start with a letter; use letters, digits and underscores, up to 80 characters.', fields=['cell']))
        model = design.get('model', self.current_model)
        if model not in self.models:
            errors.append(dict(part='body', message='Select an available device model.', fields=['model']))
            return errors
        issue = option_issue(model, design['parameters'])
        if issue:
            errors.append(dict(part='body', code=issue['code'], message=issue['message'], fields=issue['fields']))
        for key, entry in self.schema_for(model).items():
            if not shielding_parameter_active(key, design['parameters']):
                continue
            value = design['parameters'].get(key, None if entry.get('optional') else entry.get('default'))
            kind = entry.get('type', 'float')
            part = entry.get('part', 'parameters')
            if entry.get('optional') and value is None:
                continue
            invalid = False
            if kind == 'bool':
                invalid = not isinstance(value, bool)
            elif kind == 'enum':
                invalid = value not in entry.get('options', [])
            else:
                invalid = isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                if not invalid:
                    minimum, maximum = entry.get('min', 0), entry.get('max', 5000)
                    invalid = value < minimum or value > maximum
                    if kind == 'int':
                        invalid = invalid or not float(value).is_integer()
            if invalid:
                rule = 'one of {}'.format(', '.join(map(str, entry.get('options', [])))) if kind == 'enum' else 'a boolean' if kind == 'bool' else 'a finite {} in [{}, {}]'.format('integer' if kind == 'int' else 'number', entry.get('min', 0), entry.get('max', 5000))
                errors.append(dict(part=part, message='{} must be {}.'.format(entry.get('label', key), rule), fields=[key]))
        names = {layer['name'] for layer in (library or {}).get('layers', [])}
        for role in self.active_model_roles(model, design['parameters']):
            if design['layers'].get(role) not in names:
                errors.append(dict(part=role, message='Select a metal layer from the attached PDK.', fields=[role]))
        variants = [key for key, _title in TransformerApp.model_structures(self, model)]
        if variants and design.get('structure') not in variants:
            errors.append(dict(part='body', message='Select a valid lead mode for this model.', fields=['structure']))
        return errors

    def _changed(self, *_args):
        if not self.suspended and not self.generating:
            self.kept_status = ''
            self.invalidate()

    def invalidate(self, immediate=False):
        # Draft edits never submit geometry work or replace the applied snapshot themselves: the live preview (a
        # timer) or the Apply button does.
        if self.generating or self.suspended:
            return
        self.exit_leg_mode()
        self.dirty = True
        if self.live_on():
            self.draft_status.set('')
            self._schedule_live()
        else:
            self.draft_status.set('Edited, not applied')
            self.status.set('The preview shows the last applied design. Press Apply to update it.')
        self.schedule_redraw()
        self.update_controls()

    def apply_parameters(self):
        if self.generating or self.context_busy or self.preset_busy or self.preview_busy:
            return
        design = self.collect_design()
        errors = self.local_errors(design)
        self.draft_invalid = bool(errors)
        if errors:
            self.draft_status.set('Not applied')
            self.render_messages(errors)
            self.status.set('Adjust the marked inputs: ' + errors[0]['message'])
            self.schedule_redraw()
            return
        self._save_body_draft()
        self.applied_design = copy.deepcopy(design)
        self.dirty = False
        self.revision += 1
        self.preview_ok = False
        self.draft_status.set('')
        self.preview()

    def recheck_applied(self):
        if self.applied_design and not self.dirty:
            self.preview()

    def preview(self):
        if self.generating or self.context_busy or self.preset_busy or self.preview_busy or not self.applied_design:
            return
        self.preview_busy = True
        self.preview_state.set('Checking')
        self.status.set(getattr(self, 'kept_status', '') or 'Checking the layout...')
        self.preview_task = self.submit('preview', TransformerApp._start_metals(self, self.applied_design))
        self.update_controls()

    def generate(self):
        if getattr(self, 'emx_page', None) is not None and self.emx_page.is_running:
            self.status.set('The EM run is writing its own layouts. Generate layout is available again when it has finished.')
            return
        if self.generating or self.preset_busy or self.dirty or not self.applied_design or not self.preview_ok or self.preview_revision != self.revision or self.preview_busy or self.context_busy:
            return
        design = copy.deepcopy(self.applied_design)
        if (self.library or {}).get('offline'):
            self._export_geometry(design)
            return
        if (design['library'], design['cell']) == self.generated_target:
            return
        self.generating = True
        self.status.set('Writing {}/{} and reading it back...'.format(design['library'], design['cell']))
        self.submit('generate', design)
        self.update_controls()

    def update_controls(self):
        ready = self.library is not None and self.library.get('available')
        snapshot = self.applied_design or {}
        target_is_new = (snapshot.get('library'), snapshot.get('cell')) != self.generated_target
        frozen = self.generating or self.preset_busy
        campaign_running = bool(getattr(self, 'emx_page', None) and self.emx_page.is_running)
        enabled = ready and target_is_new and self.preview_ok and self.preview_revision == self.revision and not self.dirty and bool(snapshot) and not frozen and not self.preview_busy and not self.context_busy and not campaign_running
        self.generate_button.configure(state='normal' if enabled else 'disabled', text='Generating…' if self.generating else
                                       'Save geometry…' if (self.library or {}).get('offline') else 'Generate layout')
        self.apply_button.configure(state='normal' if ready and not frozen and not self.context_busy and not self.preview_busy else 'disabled')
        for button in [self.context_button, self.custom_button]:
            button.configure(state='disabled' if self.context_busy or frozen else 'normal')
        for button in [self.export_button, self.import_button]:
            button.configure(state='normal' if ready and not frozen else 'disabled')
        if self.dirty and not TransformerApp.live_on(self) and hasattr(self, 'param_head'):
            self.apply_button.configure(style='Primary.TButton')
        elif hasattr(self, 'param_head'):
            self.apply_button.configure(style='TButton')
        if hasattr(self, 'param_head'):
            self.apply_button.grid_remove() if TransformerApp.live_on(self) and not self.draft_invalid else self.apply_button.grid()
        for key, widget in self.field_widgets.items():
            if isinstance(widget, ttk.Combobox):
                widget.configure(state='disabled' if frozen or (key in ROLES and not self.library) or (key == 'library' and self.bound_library) else 'readonly')
            else:
                widget.configure(state='disabled' if frozen else 'normal')
        draft = {name: boolean_value(self.vars[name].get()) for name in
                 ('pgs_enabled', 'ring_enabled', 'pgs_connect_ring')}
        pgs, ring, linked = shielding_state(draft)
        for button in self.structure_buttons:
            button.configure(state='disabled' if frozen else 'normal')
        for buttons, active in ((self.pgs_shape_buttons, pgs), (self.ring_shape_buttons, ring)):
            for button in buttons:
                button.configure(state='disabled' if frozen or not active else 'normal')
        for name in ('pgs_checkbox', 'ring_checkbox'):
            button = getattr(self, name, None)
            if button is not None:
                button.configure(state='disabled' if frozen else 'normal')
        for key, widget in self.field_widgets.items():
            if (key in SHARED_ROLES and not shielding_role_active(key, draft) or
                    key in SHARED_KEYS and not shielding_parameter_active(key, draft)):
                widget.configure(state='disabled')
        self.spine_checkbox.configure(state='disabled' if frozen or not pgs else 'normal')
        self._refresh_extent_lines()
        for key, line in getattr(self, 'extent_lines', {}).items():
            line['box'].configure(state='disabled' if frozen or not shielding_parameter_active(key, draft) else 'normal')
        boxes = [metal.box for metal in getattr(self, 'auto_metals', {}).values() if metal.box is not None]
        for box in boxes:
            box.configure(state='disabled' if frozen or not self.library else 'normal')
        self.ground_checkbox.configure(state='disabled' if frozen or not (pgs and ring) else 'normal')
        self.field_widgets['pgs_spine_width'].configure(state='disabled' if frozen or not pgs or self.spine_follow.get() else 'normal')
        self.field_widgets['ground_route_width'].configure(state='disabled' if frozen or not linked else 'normal')
        self.field_widgets['ground_route'].configure(state='disabled' if frozen or not linked else 'readonly')
        for role in ('tap', 'secondary_tap'):
            if role in self.field_widgets:
                enabled = role in self.active_model_roles()
                self.field_widgets[role].configure(state='readonly' if enabled and self.library and not frozen else 'disabled')
        if getattr(self, 'leg_mode', False):
            # The applied design is edited in place; draft inputs stay locked.
            for widget in self.field_widgets.values():
                widget.configure(state='disabled')
            for button in ([self.apply_button, self.import_button, self.context_button, self.custom_button,
                            self.spine_checkbox, self.ground_checkbox] + list(self.structure_buttons) +
                           list(self.pgs_shape_buttons) + list(self.ring_shape_buttons) +
                           [getattr(self, name) for name in ('pgs_checkbox', 'ring_checkbox') if getattr(self, name, None) is not None] + boxes +
                           [line['box'] for line in getattr(self, 'extent_lines', {}).values()]):
                button.configure(state='disabled')
            self._update_leg_buttons()
        leg_button = getattr(self, 'leg_button', None)
        if leg_button is not None:
            leg_button.configure(state='disabled' if self.generating else 'normal')
        if self.context_busy or self.preview_busy or self.generating or self.preset_busy:
            self.progress.grid()
            self.progress.start(14)
        else:
            self.progress.stop()
            self.progress.grid_remove()
        TransformerApp._show_used_fields(self, pgs, ring, linked)
        TransformerApp._update_library_button(self)
        if getattr(self, 'refresh_status', None):
            self.refresh_status()

    def render_messages(self, errors=None, warnings=None):
        errors, warnings = normalize_messages(errors), merge_messages(self._library_warnings(), normalize_messages(self.workspace_warnings, part='library'),
                                                                           getattr(self, 'pack_warnings', []), warnings)
        for key, widget in self.field_widgets.items():
            if isinstance(widget, (ttk.Combobox, ttk.Entry)):
                widget.configure(style='TCombobox' if isinstance(widget, ttk.Combobox) else 'TEntry')
        for item in self.error_tree.get_children():
            self.error_tree.delete(item)
        self.messages = {}
        for items, tag in [(errors, 'error'), (warnings, 'warning')]:
            for message in items:
                iid = str(len(self.messages))
                self.messages[iid] = message
                self.error_tree.insert('', 'end', iid=iid, values=(PARTS.get(message.get('part'), message.get('part', 'Parameters')), message.get('message', '')), tags=(tag,))
                if tag == 'error':
                    for field in message.get('fields', []):
                        key = field.replace('parameters.', '').replace('layers.', '')
                        if key in self.field_widgets and isinstance(self.field_widgets[key], (ttk.Combobox, ttk.Entry)):
                            widget = self.field_widgets[key]
                            widget.configure(style='Invalid.TCombobox' if isinstance(widget, ttk.Combobox) else 'Invalid.TEntry')
        notes = '  ·  {} warning{}'.format(len(warnings), '' if len(warnings) == 1 else 's') if warnings else ''
        if errors:
            self.validation_label.configure(text='{} problem{} to fix'.format(len(errors), '' if len(errors) == 1 else 's') + notes, foreground=COLORS['red'])
        elif self.preview_ok:
            self.validation_label.configure(text='Layout is valid' + notes, foreground=COLORS['green'])
        elif warnings:
            self.validation_label.configure(text=notes.strip(' ·'), foreground=COLORS['gold'])
        else:
            self.validation_label.configure(text='Not checked yet', foreground=COLORS['muted'])
        # problems unfold by themselves; warnings stay as they were left
        TransformerApp._show_message_rows(self, bool(errors) or getattr(self, 'messages_open', False) and bool(warnings) and not getattr(self, 'messages_auto', False))
        self.messages_auto = bool(errors)

    def _callback_error(self, exception_type, value, tb):
        diagnostic = runtime_config.user_cache_dir() / 'ui_diagnostics.log'
        try:
            diagnostic.parent.mkdir(parents=True, exist_ok=True)
            with diagnostic.open('a', encoding='utf-8') as stream:
                stream.write('\n' + datetime.datetime.now().isoformat(timespec='seconds') + '\n')
                stream.write(''.join(traceback.format_exception(exception_type, value, tb)))
        except OSError:
            pass
        self.preview_ok = False
        try:
            self.status.set('Interface operation failed: {}. Diagnostics: {}'.format(value, diagnostic))
            self.render_messages([dict(part='system', message=str(value), fields=[])])
            self.update_controls()
        except tk.TclError:
            pass

    def _focus_error(self, _event):
        selected = self.error_tree.selection()
        if not selected:
            return
        error = self.messages.get(selected[0], {})
        self.status.set(error.get('message', ''))
        for field in error.get('fields', []):
            key = field.replace('parameters.', '').replace('layers.', '')
            if key in self.field_widgets:
                if key == 'library':
                    self.set_target_visible(True)
                    self.root.update_idletasks()
                tab = self.field_tabs.get(key)
                if tab:
                    self.notebook.select(self.pages[tab])
                    self.root.update_idletasks()
                    page = self.pages[tab]
                    widget_y = self.field_widgets[key].winfo_rooty() - page.content.winfo_rooty()
                    page.canvas.yview_moveto(max(0, (widget_y - 40) / max(1, page.content.winfo_height())))
                self.field_widgets[key].focus_set()
                break

    @staticmethod
    def _bounds_valid(bounds):
        return isinstance(bounds, list) and len(bounds) == 2 and all(isinstance(p, list) and len(p) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in p) for p in bounds) and bounds[1][0] > bounds[0][0] and bounds[1][1] > bounds[0][1]

    def layer_color(self, layer):
        layers = (self.geometry_design or {}).get('layers', {})
        for role in ('body', 'secondary', 'crossing', 'tap', 'secondary_tap', 'pgs', 'ring', 'ground_route'):
            if layers.get(role) == layer:
                return ROLE_COLORS[role]
        return ROLE_COLORS['other']

    def polygon_color(self, polygon):
        # A TAP or ring may share its metal with another role (a coplanar TAP
        # often uses the ring metal); colour those parts by role, not metal.
        part = polygon.get('part')
        if part in ('pgs', 'tap'):
            return ROLE_COLORS[part]
        if part == 'ring' and (self.geometry_design or {}).get('layers', {}).get('tap') == polygon['layer']:
            return ROLE_COLORS['ring']
        return self.layer_color(polygon['layer'])

    def refresh_legend(self):
        for widget in self.legend.winfo_children():
            widget.destroy()
        layers = list(dict.fromkeys([p['layer'] for p in (self.geometry or {}).get('polygons', [])] +
                                    [p['layer'] for p in (self.geometry or {}).get('ports', []) if p.get('layer')]))
        orders = {layer['name']: layer.get('order', 0) for layer in (self.preview_library or {}).get('layers', [])}
        layers.sort(key=lambda name: -orders.get(name, 0))
        self.layer_flags = {}
        for layer in layers:
            flag = tk.BooleanVar(value=self.layer_visible.get(layer, True))
            self.layer_flags[layer] = flag
            style_name = 'Layer{}.TCheckbutton'.format(len(self.layer_flags))
            color = self.layer_color(layer)
            style = ttk.Style(self.root)
            style.configure(style_name, foreground=color)
            style.map(style_name, foreground=[('!selected', COLORS['muted']), ('active', color)])
            button = ttk.Checkbutton(self.legend, text=layer, variable=flag, style=style_name,
                                     command=lambda name=layer, var=flag: self._toggle_layer(name, var.get()))
            button.pack(side='left', padx=(0, 12))
            ui_kit.Tooltip(button, 'Show or hide {} in the preview.'.format(layer))

    def _toggle_layer(self, layer, value):
        self.layer_visible[layer] = value
        self.schedule_redraw()

    def update_metrics(self):
        if not self.geometry:
            return
        bounds = self.geometry['bounds']
        ring_gap = self.geometry.get('metrics', {}).get('actual_ring_body_gap')
        text = '{:.1f} × {:.1f} µm'.format(bounds[1][0] - bounds[0][0], bounds[1][1] - bounds[0][1])
        if ring_gap is not None:
            text += '   ·   coil to ring {:.2f} µm'.format(ring_gap)
        self.metrics.set(text)

    def fit_view(self):
        if not self.geometry:
            return
        bounds = self.geometry['bounds']
        width = (bounds[1][0] - bounds[0][0]) * 1.6
        height = (bounds[1][1] - bounds[0][1]) * 1.3
        ratio = max(1, self.canvas.winfo_width()) / max(1, self.canvas.winfo_height())
        self.view = [(bounds[0][0] + bounds[1][0]) / 2, (bounds[0][1] + bounds[1][1]) / 2,
                     max(width, height * ratio), max(height, width / ratio)]
        self.zoom = 1.0
        self.zoom_label.configure(text='100%')
        self.schedule_redraw()

    def scale(self):
        return min(self.canvas.winfo_width() / self.view[2], self.canvas.winfo_height() / self.view[3]) if self.view else 1

    def xy(self, x, y):
        scale = self.scale()
        return (self.canvas.winfo_width() / 2 + (x - self.view[0]) * scale,
                self.canvas.winfo_height() / 2 - (y - self.view[1]) * scale)

    def zoom_view(self, factor, anchor=None):
        if not self.view:
            return
        target = min(8, max(.35, self.zoom * factor))
        factor = target / self.zoom
        old_scale = self.scale()
        if anchor:
            ax = self.view[0] + (anchor[0] - self.canvas.winfo_width() / 2) / old_scale
            ay = self.view[1] - (anchor[1] - self.canvas.winfo_height() / 2) / old_scale
            self.view[0] = ax - (ax - self.view[0]) / factor
            self.view[1] = ay - (ay - self.view[1]) / factor
        self.view[2] /= factor
        self.view[3] /= factor
        self.zoom = target
        self.zoom_label.configure(text='{}%'.format(round(self.zoom * 100)))
        self.schedule_redraw()

    def _canvas_resize(self, _event):
        for label in (self.library_detail_label, self.runtime_detail_label):
            label.configure(wraplength=max(600, self.root.winfo_width() - 80))
        if self.geometry and self.zoom == 1:
            self.fit_view()
        else:
            self.schedule_redraw()

    def _pan_press(self, event):
        self.press_at = (event.x, event.y)
        self.pin_drag = None
        if getattr(self, 'leg_mode', False):
            self.canvas.focus_set()
            if self.leg_drag_start(event.x, event.y):
                return
        if self.view:
            self.pan_start = (event.x, event.y, self.view[0], self.view[1], self.scale())

    def _pan_release(self, event):
        self.pan_start = None
        start, self.press_at = getattr(self, 'press_at', None), None
        moved = start and math.hypot(event.x - start[0], event.y - start[1]) >= 4
        if getattr(self, 'pin_drag', None):
            if moved:
                self.leg_drag_finish()
                return
            self.leg_drag_cancel(quiet=True)
        if getattr(self, 'leg_mode', False) and start and not moved:
            self.leg_canvas_click(event.x, event.y)

    # pin dragging ------------------------------------------------------------
    def leg_drag_start(self, cx, cy):
        """Press on a pin: grab it so it can be dragged along its own leg."""
        if not self._leg_edit_ready():
            return False
        hit = self.leg_hit(cx, cy)
        if not hit or hit[0] != 'pin':
            return False
        leg = self._leg(hit[1])
        pin = self.leg_layout[hit[1]][hit[2]]
        port, problem = self._place(leg, pin)
        if leg is None or problem:
            return False
        projected = leg_project(leg, *self._world(cx, cy))
        self.pin_drag = dict(leg=hit[1], index=hit[2], original=copy.deepcopy(pin),
                             grab=projected[1] - port['leg_distance'], distance=port['leg_distance'])
        self.leg_selected, self.leg_pin_selected = hit[1], (hit[1], hit[2])
        return True

    def _drag_distance(self, leg, desired, length):
        """Clamp a dragged pin to the leg and keep it on one straight section."""
        desired = min(max(0.0, desired), leg['length'] - length)
        grid = self.leg_grid or 0.001
        best = None
        for s0, s1, a, b in leg_segments(leg['centerline']):
            diagonal = abs(b[0] - a[0]) > 1e-9 and abs(b[1] - a[1]) > 1e-9
            if diagonal or s1 - s0 < length - 1e-9:
                continue
            candidate = min(max(desired, s0), s1 - length)
            if best is None or abs(candidate - desired) < abs(best - desired):
                best = candidate
        if best is None:
            return None
        return round(round(best / grid) * grid, 9)

    def _drag_pin(self):
        """The pin being dragged, or None (the drag is dropped) if it no longer exists."""
        drag = getattr(self, 'pin_drag', None)
        if not drag:
            return None
        pins = self.leg_layout.get(drag['leg'], [])
        if drag['index'] >= len(pins) or pins[drag['index']].get('name') != drag['original']['name'] or not self._leg(drag['leg']):
            self.pin_drag = None
            return None
        return pins[drag['index']]

    def leg_drag_move(self, cx, cy):
        drag = getattr(self, 'pin_drag', None)
        pin = self._drag_pin()
        if pin is None or not self.view:
            return False
        leg = self._leg(drag['leg'])
        projected = leg_project(leg, *self._world(cx, cy))
        distance = self._drag_distance(leg, projected[1] - drag['grab'], pin['length'])
        if distance is None:
            return False
        drag['distance'] = distance
        pin['ratio'] = round(min(1.0, distance / leg['length']), 9)
        self.status.set('Dragging {}: {:.3f} μm from the free end of {}. Release to apply.'.format(pin['name'], distance, drag['leg']))
        self.schedule_redraw()
        return True

    def leg_drag_finish(self):
        drag = getattr(self, 'pin_drag', None)
        pin = self._drag_pin()
        self.pin_drag = None
        if pin is None:
            return False
        leg_id, index = drag['leg'], drag['index']
        problems = self._leg_problems(leg_id, self.leg_layout[leg_id])
        if problems:
            self.leg_layout[leg_id][index] = drag['original']
            self.status.set('Pin not moved: ' + problems[0])
            self.schedule_redraw()
            self._refresh_leg_panel()
            return False
        settle_contact(pin, drag['distance'], drag['original']['ratio'] * self._leg(leg_id)['length'])
        self._select_pin_object(leg_id, pin)
        self._commit_leg_layout('Pin {} moved to {:.3f} μm from the free end of {}.'.format(pin['name'], drag['distance'], leg_id))
        return True

    def leg_drag_cancel(self, quiet=False):
        drag = getattr(self, 'pin_drag', None)
        pin = self._drag_pin()
        self.pin_drag = None
        if pin is None:
            return False
        self.leg_layout[drag['leg']][drag['index']] = drag['original']
        self.leg_pin_selected = (drag['leg'], drag['index'])
        if not quiet:
            self.status.set('Pin drag cancelled.')
        self._refresh_leg_panel()
        self.schedule_redraw()
        return True

    def _canvas_double(self, event):
        if not getattr(self, 'leg_mode', False):
            return
        hit = self.leg_hit(event.x, event.y)
        if hit and hit[0] == 'pin':
            self.leg_selected, self.leg_pin_selected = hit[1], (hit[1], hit[2])
            self._refresh_leg_panel()
            self.rename_leg_pin_dialog()

    def _pan_move(self, event):
        if getattr(self, 'pin_drag', None):
            self.leg_drag_move(event.x, event.y)
            return
        if not self.pan_start:
            return
        x, y, cx, cy, scale = self.pan_start
        self.view[0] = cx - (event.x - x) / scale
        self.view[1] = cy + (event.y - y) / scale
        self.schedule_redraw()

    def _wheel(self, event):
        direction = -1 if getattr(event, 'num', None) == 4 or getattr(event, 'delta', 0) > 0 else 1
        widget = event.widget
        if widget == self.canvas:
            self.zoom_view(1.12 if direction < 0 else 1 / 1.12, (event.x, event.y))
            return 'break'
        while widget is not None:
            for page in self.pages.values():
                if widget == page or widget == page.canvas:
                    page.canvas.yview_scroll(direction * 3, 'units')
                    return 'break'
            widget = getattr(widget, 'master', None)

    def live_on(self):
        variable = getattr(self, 'live_preview', None)
        return variable is not None and bool(variable.get())

    def _empty_canvas_text(self):
        """(headline, detail, button text or '', command) of the empty preview."""
        if self.context_busy:
            held = self._library_queue()
            if held:
                return 'Waiting to read the library', held, '', None
            return 'Reading the library…', 'Metals and via rules come from its technology.  About 20 seconds.', '', None
        if self.library_error and not (self.library or {}).get('available'):
            return ('The library was not read: no turn from the lock or queue' if self.library_error.startswith('The command wrapper') else
                    'The library could not be read'), self.library_error, 'Try again', self.retry_library
        if not (self.library or {}).get('available'):
            return 'Choose a library to start', 'Flux reads the metals and via rules from the library’s technology.', 'Load library…', self.custom_library
        if self.preview_busy or self.live_on() and not getattr(self, 'draft_invalid', False):
            return 'Drawing the layout…', '', '', None
        if getattr(self, 'draft_invalid', False):
            return 'Some inputs need attention', 'They are marked in the form and listed below.', '', None
        return 'No layout yet', 'Press Apply to draw the parameters.', '', None

    def _library_queue(self):
        """What the library read waits for, with the time so far ('' when it runs)."""
        import command_hook
        words, since = command_hook.WAITING.get('virtuoso', ('', 0))
        return 'Another job may hold Virtuoso.  Waiting for %s for %d s.' % (words, time.monotonic() - since) if words else ''

    def retry_library(self):
        """The read that failed, once more."""
        if not self.context_busy and self.library_request:
            kind, args = self.library_request
            self.context_busy = True
            self.status.set('Reading the library again...')
            self.submit(kind, *args)
            self.update_controls()
            self.schedule_redraw()

    def _draw_empty(self, canvas, width, height):
        headline, detail, action, command = self._empty_canvas_text()
        canvas.create_text(width / 2, height / 2 - 16, text=headline, fill=COLORS['text'], font=(self.canvas_font[0], 14, 'bold'))
        canvas.create_text(width / 2, height / 2 + 12, text=detail, fill=COLORS['muted'], font=(self.canvas_font[0], 10), width=max(200, width - 80), justify='center', anchor='n' if len(detail) > 120 else 'center')
        if action:
            if getattr(self, 'empty_button', None) is None:
                self.empty_button = ttk.Button(canvas, text=action, command=command)
            self.empty_button.configure(text=action, command=command)
            drop = 40 if len(detail) > 120 else 0
            canvas.create_window(width / 2, height / 2 + 50 + drop, window=self.empty_button)
            self._draw_start_links(canvas, width / 2, height / 2 + 90 + drop)

    def _draw_start_links(self, canvas, x, y):
        """Below the start button: the libraries used before, and the example that needs no Cadence."""
        links = [('{}  ·  {}'.format(row['library'], row['workspace']),
                  lambda row=row: self.bind_workspace_library(row['library'], row['workspace'], row['cds_lib']))
                 for row in site_detect.recent()[:3]]
        if links:
            canvas.create_text(x, y, text='Used before', fill=COLORS['muted'], font=(self.canvas_font[0], 9))
            y += 22
        links.append(('Try the example technology, without Cadence', self.open_example))
        for text, command in links:
            item = canvas.create_text(x, y, text=text, fill=COLORS['accent'], font=(self.canvas_font[0], 10))
            canvas.tag_bind(item, '<Button-1>', lambda _e, run=command: run())
            canvas.tag_bind(item, '<Enter>', lambda _e: canvas.configure(cursor='hand2'))
            canvas.tag_bind(item, '<Leave>', lambda _e: canvas.configure(cursor=''))
            y += 22

    def schedule_redraw(self):
        if self.redraw_after:
            self.root.after_cancel(self.redraw_after)
        self.redraw_after = self.root.after(16, self.redraw)

    def redraw(self):
        self.redraw_after = None
        canvas = self.canvas
        canvas.delete('all')
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if not self.geometry or not self.view:
            self._draw_empty(canvas, width, height)
            return
        text_font = getattr(self, 'canvas_font', ('liberation sans', 9))
        scale = self.scale()
        grid = 10 ** math.floor(math.log10(max(self.view[2] / 30, .01)))
        if self.view[2] / grid > 65:
            grid *= 2
        xmin, xmax = self.view[0] - self.view[2] / 2, self.view[0] + self.view[2] / 2
        ymin, ymax = self.view[1] - self.view[3] / 2, self.view[1] + self.view[3] / 2
        for i in range(math.floor(xmin / grid), math.ceil(xmax / grid) + 1):
            x = self.xy(i * grid, 0)[0]
            canvas.create_line(x, 0, x, height, fill=GRID_COLOR)
        for i in range(math.floor(ymin / grid), math.ceil(ymax / grid) + 1):
            y = self.xy(0, i * grid)[1]
            canvas.create_line(0, y, width, y, fill=GRID_COLOR)
        ox, oy = self.xy(0, 0)
        canvas.create_line(ox, 0, ox, height, fill=AXIS_COLOR, dash=(4, 5))
        canvas.create_line(0, oy, width, oy, fill=AXIS_COLOR, dash=(4, 5))
        orders = {layer['name']: layer.get('order', 0) for layer in (self.preview_library or {}).get('layers', [])}
        leg_mode = getattr(self, 'leg_mode', False)
        for polygon in sorted(self.geometry.get('polygons', []), key=lambda p: orders.get(p['layer'], 100)):
            layer = polygon['layer']
            if not self.layer_visible.get(layer, True):
                continue
            points = [value for point in polygon['points'] for value in self.xy(*point)]
            color = TransformerApp.polygon_color(self, polygon)  # also used on lightweight test doubles
            if leg_mode:
                # Legs are redrawn at full brightness by the leg overlay.
                color = dim_color(color)
                canvas.create_polygon(*points, fill=color, outline=color, width=.6,
                                      tags=('geometry', 'dimmed', layer, polygon.get('part', 'body')))
                continue
            canvas.create_polygon(*points, fill=color, outline=color, width=.6, tags=('geometry', layer, polygon.get('part', 'body')))
        via_cut_budget = 1000
        for via in self.geometry.get('vias', []):
            if not any(self.layer_visible.get(via.get(role, ''), True) for role in ('lower', 'upper')):
                continue
            if not self._bounds_valid(via.get('bbox')):
                continue
            x0, y0 = self.xy(*via['bbox'][0])
            x1, y1 = self.xy(*via['bbox'][1])
            if leg_mode:
                canvas.create_rectangle(x0, y1, x1, y0, outline=dim_color(VIA_COLOR), width=1, dash=(2, 2), tags=('via', 'dimmed'))
                continue
            canvas.create_rectangle(x0, y1, x1, y0, outline=VIA_COLOR, width=1, dash=(2, 2), tags=('via',))
            origin, cuts, spacing = via.get('origin'), via.get('cut_size'), via.get('cut_spacing')
            rows, cols = via.get('rows', 0), via.get('columns', 0)
            if origin and cuts and spacing and rows > 0 and cols > 0 and rows * cols <= via_cut_budget and min(cuts) * scale >= 1.5:
                cw, ch = cuts
                sx, sy = spacing
                full_x, full_y = cols * cw + (cols - 1) * sx, rows * ch + (rows - 1) * sy
                for row in range(rows):
                    for col in range(cols):
                        x, y = origin[0] - full_x / 2 + col * (cw + sx), origin[1] - full_y / 2 + row * (ch + sy)
                        xa, ya = self.xy(x, y)
                        xb, yb = self.xy(x + cw, y + ch)
                        canvas.create_rectangle(xa, yb, xb, ya, fill=VIA_COLOR, outline='', tags=('via_cut',))
                via_cut_budget -= rows * cols
        pin_colors = pin_layer_colors(self.geometry)
        pins = [] if leg_mode else pin_annotations(self.geometry, self.layer_visible, self.xy, width, height)
        if leg_mode:
            self._draw_leg_overlay(canvas, width, height, scale)
        for pin in pins:
            x0, y0, x1, y1 = pin['region']
            color = pin_colors.get(pin['layer'], '#95b3cb')
            canvas.create_rectangle(x0, y0, x1, y1, fill=color, outline=color, width=2, tags=('port',))
        label_boxes = []
        for pin in pins:
            color = pin_colors.get(pin['layer'], '#95b3cb')
            label = canvas.create_text(*pin['point'],
                                       text=pin['name'], fill=color, font=PIN_LABEL_FONT, tags=('port_label',))
            box = canvas.bbox(label)
            if box:
                dx, dy, placed_box, frameless = pin_label_offset(
                    pin, box, [p['region'] for p in pins], label_boxes, width, height)
                canvas.move(label, dx, dy)
                label_boxes.append(placed_box)
                if frameless:
                    shadow = canvas.create_text(*pin['point'], text=pin['name'], fill='#101010',
                                                font=PIN_LABEL_FONT, tags=('port_label_shadow',))
                    canvas.move(shadow, dx + 1, dy + 1)
                    canvas.tag_lower(shadow, label)
                    canvas.itemconfigure(label, fill='#ffffff')
                else:
                    bg = canvas.create_rectangle(*placed_box, fill=CANVAS_BG, outline=color, tags=('port_label',))
                    canvas.tag_lower(bg, label)
        # scale bar
        step = max((value for value in (n * 10 ** e for e in range(-2, 4) for n in (1, 2, 5)) if value * scale <= 130), default=1)
        canvas.create_line(14, height - 16, 14 + step * scale, height - 16, fill=COLORS['muted'], width=2)
        canvas.create_text(20 + step * scale, height - 16, anchor='w', text='{:g} µm'.format(step), fill=COLORS['muted'], font=text_font)
        live = TransformerApp.live_on(self)
        text = ('' if getattr(self, 'preview_busy', False) else 'Showing the last valid layout' if self.dirty and getattr(self, 'draft_invalid', False) else
                'Edited, not applied' if self.dirty and not live else '' if self.dirty else 'This layout has problems' if not self.preview_ok else '')
        if text:
            badge = canvas.create_text(width - 20, 20, anchor='ne', text=text, fill=COLORS['gold'], font=text_font)
            x0, y0, x1, y1 = canvas.bbox(badge) or (0, 0, 0, 0)
            canvas.tag_lower(canvas.create_rectangle(x0 - 8, y0 - 5, x1 + 8, y1 + 5, fill=COLORS['raised'], outline=COLORS['border']), badge)

    # ------------------------------------------------------------------
    # Leg Pin manager
    # ------------------------------------------------------------------
    def _build_leg_panel(self, parent):
        panel = ttk.Frame(parent)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(2, weight=1)
        ttk.Label(panel, text='Leg pins', style='H2.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(panel, text='Click a lead to mark where a new pin goes; drag a pin along its lead; double-click to rename; '
                  'Delete removes it.  Distances count from the free end, in µm.',
                  style='Muted.TLabel', wraplength=320, justify='left').grid(row=1, column=0, sticky='ew', pady=(3, 6))
        holder = ttk.Frame(panel)
        holder.grid(row=2, column=0, sticky='nsew')
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        tree = ttk.Treeview(holder, columns=('distance', 'length', 'port'), show='tree headings', height=8, selectmode='browse')
        tree.heading('#0', text='Leg / pin')
        tree.heading('distance', text='From end')
        tree.heading('length', text='Length')
        tree.heading('port', text='EMX port')
        tree.column('#0', width=118, minwidth=90)
        tree.column('distance', width=66, minwidth=60, anchor='e')
        tree.column('length', width=56, minwidth=50, anchor='e')
        tree.column('port', width=72, minwidth=64)
        tree.tag_configure('leg', foreground=COLORS['gold'])
        tree.tag_configure('missing', foreground=COLORS['red'])
        tree.tag_configure('problem', foreground=COLORS['red'])
        tree.tag_configure('shared', foreground=LEG_PIN_COLOR)
        tree.grid(row=0, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(holder, orient='vertical', command=tree.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        tree.configure(yscrollcommand=scroll.set)
        tree.bind('<<TreeviewSelect>>', self._leg_tree_selected)
        tree.bind('<Double-Button-1>', lambda _e: self.rename_leg_pin_dialog() if self.leg_pin_selected else None)
        tree.bind('<Delete>', lambda _e: self.delete_leg_pin())
        self.leg_tree = tree
        editor = ttk.Frame(panel)
        editor.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        for column, weight in ((1, 1), (3, 1)):
            editor.columnconfigure(column, weight=weight)
        self.leg_entries = []

        def entry(row, column, label, variable, command, span=1):
            ttk.Label(editor, text=label, style='Muted.TLabel').grid(row=row, column=column, sticky='w', padx=(0 if column == 0 else 6, 5), pady=(0, 5))
            widget = ttk.Entry(editor, textvariable=variable, width=7)
            widget.grid(row=row, column=column + 1, columnspan=span, sticky='ew', pady=(0, 5))
            widget.bind('<Return>', lambda _e: command())
            self.leg_entries.append(widget)

        entry(0, 0, 'Name', self.leg_name_var, self._rename_from_entry, span=3)
        entry(1, 0, 'From end', self.leg_distance_var, self._geometry_from_entries)
        entry(1, 2, 'Length', self.leg_length_var, self._geometry_from_entries)
        self.leg_rename_button = ttk.Button(editor, text='Rename', command=self._rename_from_entry, width=7)
        self.leg_rename_button.grid(row=0, column=4, padx=(6, 0), pady=(0, 5), sticky='ew')
        self.leg_move_button = ttk.Button(editor, text='Set', command=self._geometry_from_entries, width=7)
        self.leg_move_button.grid(row=1, column=4, padx=(6, 0), pady=(0, 5), sticky='ew')
        ttk.Label(editor, text='EMX port', style='Muted.TLabel').grid(row=2, column=0, sticky='w', padx=(0, 5), pady=(0, 5))
        self.leg_port_var = tk.StringVar(value='')
        self.leg_port_box = ttk.Combobox(editor, textvariable=self.leg_port_var, values=PORT_CHOICES, state='disabled', width=12)
        self.leg_port_box.grid(row=2, column=1, columnspan=3, sticky='ew', pady=(0, 5))
        self.leg_port_box.bind('<<ComboboxSelected>>', lambda _e: self.set_leg_pin_port(self.leg_port_var.get()))
        ui_kit.Tooltip(self.leg_port_box, 'Where the current enters.  A pin inside the leg is fed from below; at the free end, '
                       'choose the leg end or from below.')
        actions = ttk.Frame(panel)
        actions.grid(row=4, column=0, sticky='ew', pady=(3, 0))
        for column in range(2):
            actions.columnconfigure(column, weight=1, uniform='leg_actions')
        self.leg_add_button = ttk.Button(actions, text='Add pin', command=self.add_leg_pin)
        self.leg_add_button.grid(row=0, column=0, sticky='ew', padx=(0, 4))
        self.leg_delete_button = ttk.Button(actions, text='Delete pin', command=self.delete_leg_pin)
        self.leg_delete_button.grid(row=0, column=1, sticky='ew', padx=(4, 0))
        self.leg_restore_leg_button = ttk.Button(actions, text='Default for leg', command=self.restore_leg_default)
        self.leg_restore_leg_button.grid(row=1, column=0, sticky='ew', padx=(0, 4), pady=(6, 0))
        self.leg_restore_all_button = ttk.Button(actions, text='Default for all', command=self.restore_all_leg_defaults)
        self.leg_restore_all_button.grid(row=1, column=1, sticky='ew', padx=(4, 0), pady=(6, 0))
        # room for the longest hint (five lines), kept when it is shorter: the buttons above must not move between clicks
        hint = ttk.Frame(panel, height=5 * tkfont.Font(font=ttk.Style().lookup('Muted.TLabel', 'font') or 'TkDefaultFont').metrics('linespace') + 4)
        hint.grid(row=5, column=0, sticky='ew', pady=(7, 0))
        hint.pack_propagate(False)
        ttk.Label(hint, textvariable=self.leg_info, style='Muted.TLabel', wraplength=320,
                  justify='left', foreground=COLORS['gold']).pack(anchor='nw', fill='x')
        self.leg_exit_button = ttk.Button(panel, text='Done', style='Primary.TButton', command=self.exit_leg_mode)
        self.leg_exit_button.grid(row=6, column=0, sticky='ew', pady=(8, 0))
        return panel

    def leg_mode_block_reason(self):
        """None when Leg pins can open, else the reason it cannot."""
        if self.generating:
            return 'Wait for layout generation to finish.'
        if self.context_busy or self.preset_busy:
            return 'Wait for the library or preset operation to finish.'
        if not self.applied_design:
            return 'Draw a valid layout first. Leg pins are placed on the finished layout.'
        if self.dirty:
            return 'The latest edits are not applied yet. Wait for the preview, or press Apply.'
        if self.preview_busy or self.preview_revision != self.revision:
            return 'Wait for validation of the applied design to finish.'
        errors = getattr(self, 'preview_errors', [])
        if any(not str(error.get('code') or '').startswith('leg_pin_') for error in errors) or \
                (not self.preview_ok and not errors):
            return 'The applied design failed validation. Correct the reported problems first.'
        if not getattr(self, 'leg_lines', None):
            return 'This layout has no terminal legs to place pins on.'
        return None

    # 3D preview -----------------------------------------------------------------
    def is_3d(self):
        mode, view = getattr(self, 'view_mode', None), getattr(self, 'preview3d', None)
        return mode is not None and mode.get() != '2D' and view is not None and view.ok

    def switch_view(self, mode=None):
        """2D canvas, or the Layout 3D Viewer widget (created on first use)."""
        if mode is not None:
            self.view_mode.set(mode)
        mode = self.view_mode.get()
        if mode != '2D':
            if self.preview3d is None:
                ok, reason = embed.available() if embed is not None else (False, EMBED_NOTE)
                if not ok:
                    self.view_mode.set('2D')
                    self.status.set('3D preview unavailable: ' + reason)
                    self._arrange_preview()
                    return False
                self.preview3d = embed.Preview3D(self.preview_area, style='studio', theme='dark',
                                                 on_pin_click=self._pin_clicked_3d, bg=COLORS['panel'])
            if not self.preview3d.ok:
                reason = self.preview3d.reason
                self.view_mode.set('2D')
                self.status.set('3D preview unavailable: ' + reason)
                self._arrange_preview()
                return False
            self.preview3d.set_style('studio' if mode == '3D Studio' else 'metal')
        self._arrange_preview()
        if mode != '2D':
            self.push_3d()
            # OpenGL initialises when the widget is first mapped; fall back if it fails then.
            self._after_3d('_check3d_after', 400, self._check_3d)
        return True

    def _after_3d(self, slot, delay, callback):
        """One tracked Tk callback per slot (cancelled on replace and on close)."""
        previous = getattr(self, slot, None)
        if previous is not None:
            try:
                self.root.after_cancel(previous)
            except tk.TclError:
                pass
        def run():
            setattr(self, slot, None)
            callback()
        setattr(self, slot, self.root.after(delay, run))

    def cancel_pending_callbacks(self):
        """Cancel queued idle callbacks (style refresh) before the window is destroyed."""
        handle, self.style_refresh = getattr(self, 'style_refresh', None), None
        if handle is not None:
            try:
                self.root.after_cancel(handle)
            except tk.TclError:
                pass

    def _cancel_3d_callbacks(self):
        for slot in ('_pin3d_after', '_check3d_after', 'live_after'):
            handle = getattr(self, slot, None)
            setattr(self, slot, None)
            if handle is not None:
                try:
                    self.root.after_cancel(handle)
                except tk.TclError:
                    pass

    def _check_3d(self):
        view = getattr(self, 'preview3d', None)
        if view is not None and not view.ok and self.view_mode.get() != '2D':
            self.view_mode.set('2D')
            self._arrange_preview()
            self.status.set('3D preview unavailable: ' + str(view.reason))

    def _arrange_preview(self):
        """2D only, 3D only, or (Leg pins + 3D) the 2D editor beside the 3D view."""
        area = getattr(self, 'preview_area', None)
        if area is None:
            return
        three = self.is_3d()
        both = three and getattr(self, 'leg_mode', False)
        area.columnconfigure(0, weight=1, uniform='preview' if both else '')
        area.columnconfigure(1, weight=1 if both else 0, uniform='preview' if both else '')
        if three:
            self.preview3d.grid(row=0, column=1 if both else 0, sticky='nsew', padx=(6, 0) if both else 0)
        elif self.preview3d is not None:
            self.preview3d.frame.grid_remove()
        if three and not both:
            self.canvas.grid_remove()
        else:
            self.canvas.grid(row=0, column=0, sticky='nsew')

    def push_3d(self):
        """Send the current applied geometry to the 3D view (debounced by the widget)."""
        if not self.is_3d() or not self.geometry or not self.preview_library:
            return
        try:
            self.preview3d.set_scene(embed.flux_scene({'geometry': self.geometry}, self.preview_library))
        except Exception as exc:
            self.status.set('3D preview could not show this geometry: {}'.format(exc))
            return
        # The scene is rebuilt after the widget's debounce; mark the pin afterwards.
        self._after_3d('_pin3d_after', 250, self.sync_3d_pin)

    def sync_3d_pin(self):
        """Mark the selected leg pin in 3D (cleared outside Leg pins)."""
        if not self.is_3d():
            return
        name = None
        if getattr(self, 'leg_mode', False) and self.leg_pin_selected:
            pin = self._selected_pin()[2]
            name = pin['name'] if pin else None
        self.preview3d.highlight_pin(name)

    def _pin_clicked_3d(self, name):
        """A pin clicked in 3D selects that leg pin in the editor when Leg pins is open."""
        if getattr(self, 'leg_mode', False):
            matches = [(leg_id, index) for leg_id, pins in self.leg_layout.items()
                       for index, pin in enumerate(pins) if pin['name'] == name]
            if matches:
                # Same-named pins share one 3D label: repeated clicks step through them.
                current = self.leg_pin_selected
                leg_id, index = matches[(matches.index(current) + 1) % len(matches)] if current in matches else matches[0]
                self.leg_selected, self.leg_pin_selected = leg_id, (leg_id, index)
                self._refresh_leg_panel()
                self.schedule_redraw()
                self.status.set('Pin {} on leg {} selected from the 3D view.'.format(name, leg_id))
                return
        self.status.set('Pin ' + str(name))

    def toggle_leg_mode(self):
        if getattr(self, 'leg_mode', False):
            self.exit_leg_mode()
        else:
            self.enter_leg_mode()

    def enter_leg_mode(self):
        reason = self.leg_mode_block_reason()
        if reason:
            self.status.set('Leg pins unavailable: ' + reason)
            messagebox.showinfo('Leg pins', reason, parent=self.root)
            return False
        self.leg_layout = self._working_layout((self.applied_design or {}).get('leg_pins'))
        self.leg_mode = True
        self.leg_selected = self.leg_lines[0]['id']
        self.leg_pin_selected = None
        self.leg_clicks = {}
        self._show_leg_panel(True)
        self._refresh_leg_panel()
        self._arrange_preview()
        self.update_leg_status()
        self.update_controls()
        self.schedule_redraw()
        self.status.set('Leg pins: every edit takes effect at once.')
        return True

    def exit_leg_mode(self):
        if getattr(self, 'pin_drag', None):
            self.leg_drag_cancel()
        if not getattr(self, 'leg_mode', False):
            return
        self.leg_mode = False
        self.leg_pin_selected = None
        self._show_leg_panel(False)
        self._arrange_preview()
        self.sync_3d_pin()
        self.update_leg_status()
        self.update_controls()
        self.schedule_redraw()
        self.status.set('Leg pins closed. The pins are part of the design.')

    def _show_leg_panel(self, visible):
        if not hasattr(self, 'leg_panel'):
            return
        regular = (self.param_head, self.notebook, self.apply_panel)
        if visible:
            for widget in regular:
                widget.grid_remove()
            self.leg_panel.grid()
        else:
            self.leg_panel.grid_remove()
            for widget in regular:
                widget.grid()
        self.leg_button.configure(text='Close leg pins' if visible else 'Leg pins',
                                  style='ModeActive.TButton' if visible else 'TButton')

    def _working_layout(self, stored):
        layout = copy.deepcopy(getattr(self, 'leg_default', {}) or {})
        for leg, pins in (stored or {}).items():
            line = self._leg(leg)
            # The editor works on ratios: pins given from the leg root or at a point are shown at their
            # placed position (a pin that does not fit keeps ratio 0 and is reported by the checks).
            layout[leg] = [copy.deepcopy(pin) if 'ratio' in pin or line is None else
                           editor_pin(line, pin, self.leg_grid) for pin in pins]
        for pins in layout.values():
            pins.sort(key=lambda pin: pin['ratio'])
        return layout

    def _stored_layout(self, layout):
        """Only legs that differ from their default pin are stored.

        A pin given from the leg root or at a point keeps that position field unless it was edited."""
        default = getattr(self, 'leg_default', {}) or {}
        stored = {}
        for leg, pins in layout.items():
            rows = [stored_pin(pin) for pin in pins]
            # omitted only when every field of every pin (positioning, contact ...) is the default's.
            if leg not in default or not same_stored(rows, default[leg]):
                stored[leg] = rows
        return stored or None

    def _leg(self, leg_id):
        return next((leg for leg in getattr(self, 'leg_lines', []) if leg['id'] == leg_id), None)

    def _place(self, leg, pin):
        try:
            return leg_pins.place(leg, pin, self.leg_grid)
        except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
            return None, dict(code='leg_pin_place', message=str(exc))

    def _leg_problems(self, leg_id, pins):
        """Local placement checks mirroring the backend (fit, segment, overlap)."""
        leg = self._leg(leg_id)
        if not leg:
            return []
        problems, placed = [], []
        for pin in pins:
            port, problem = self._place(leg, pin)
            if problem:
                problems.append(problem['message'])
                continue
            placed.append(port)
        problems += [item['message'] for item in leg_pins.overlaps(placed)]
        return problems

    def _all_pin_names(self, skip=None):
        return [pin['name'] for leg, pins in self.leg_layout.items() for index, pin in enumerate(pins)
                if (leg, index) != skip]

    def _next_pin_name(self):
        used = set(self._all_pin_names()) | {leg['id'] for leg in self.leg_lines} | set(self.leg_layout)
        used |= set(RESERVED_PIN_NAMES) | set(getattr(self, 'leg_reserved', []))
        index = 1
        while 'pin_{}'.format(index) in used:
            index += 1
        return 'pin_{}'.format(index)

    def leg_name_rejection(self, leg_id, name):
        """Reason a pin on ``leg_id`` cannot be called ``name``; None if allowed."""
        if not leg_pins.NAME.fullmatch(name):
            return 'Pin names start with a letter and use letters, digits and underscores (up to 80 characters).'
        if name in RESERVED_PIN_NAMES or name in getattr(self, 'leg_reserved', []):
            return 'Pin name {} is reserved by another pin of this layout (ground pins cannot be reused).'.format(name)
        legs = {leg['id'] for leg in self.leg_lines} | set(self.leg_layout)
        if name in legs and name != leg_id:
            return 'Pin name {0} is the default name of leg {0}; use it only on that leg.'.format(name)
        leg = self._leg(leg_id) or {}
        kind = leg.get('kind', 'signal')
        for other_id, pins in self.leg_layout.items():
            other = self._leg(other_id)
            if other_id == leg_id or not other or not any(pin['name'] == name for pin in pins):
                continue
            if other.get('kind', 'signal') != kind:
                return 'Pin name {} is already used on {} leg {}; signal and TAP pins cannot share a name.'.format(
                    name, 'TAP' if other.get('kind') == 'tap' else 'signal', other_id)
            if other.get('net') != leg.get('net'):
                return ('Pin name {} is already used on leg {} of another winding (net {} vs {}); one terminal '
                        'cannot join separate nets.').format(name, other_id, other.get('net'), leg.get('net'))
        return None

    def _leg_edit_ready(self):
        if not getattr(self, 'leg_mode', False):
            return False
        if getattr(self, 'pin_drag', None):
            # Any other edit ends an unfinished drag first (restoring the pin).
            self.leg_drag_cancel()
        if self.generating or self.context_busy or self.preset_busy:
            self.status.set('Wait for the current generation, library or preset task before editing leg pins.')
            return False
        return True

    def _selected_pin(self, leg_id=None, index=None):
        if leg_id is None or index is None:
            if not self.leg_pin_selected:
                return None, None, None
            leg_id, index = self.leg_pin_selected
        pins = self.leg_layout.get(leg_id, [])
        if not 0 <= index < len(pins):
            return None, None, None
        return leg_id, index, pins[index]

    def _select_pin_object(self, leg_id, pin):
        pins = self.leg_layout.get(leg_id, [])
        pins.sort(key=lambda item: item['ratio'])
        self.leg_selected = leg_id
        self.leg_pin_selected = next(((leg_id, i) for i, item in enumerate(pins) if item is pin), None)

    def add_leg_pin(self, leg_id=None):
        """Add a 1 μm pin at the last click on the leg (or at its free end)."""
        if not self._leg_edit_ready():
            return False
        leg_id = leg_id or self.leg_selected
        leg = self._leg(leg_id)
        if not leg:
            self.status.set('Select a leg on the canvas or in the list before adding a pin.')
            return False
        pins = self.leg_layout.setdefault(leg_id, [])
        if len(pins) >= leg_pins.MAX_PINS_PER_LEG:
            messagebox.showerror('Cannot add pin', 'A leg holds at most {} pins.'.format(leg_pins.MAX_PINS_PER_LEG), parent=self.root)
            return False
        total = leg['length']
        length = min(leg_pins.DEFAULT_LENGTH, total)
        click = self.leg_clicks.get(leg_id)
        start = 0.0
        if click is not None:
            start = click - length / 2
            for s0, s1, _a, _b in leg_segments(leg['centerline']):
                if s0 - 1e-9 <= click <= s1 + 1e-9 and s1 - s0 >= length:
                    start = max(s0, min(start, s1 - length))
                    break
            start = max(0.0, min(start, total - length))
        name = self._next_pin_name()
        candidates = [start]
        if click is None:
            # No insert point: the free end, or the first free gap walking inward from it.
            # Keep a one-pin-length gap after an existing pin.
            for item in pins:
                port, _problem = self._place(leg, item)
                if port:
                    candidates.append(port['leg_distance'] + item['length'] + length)
            candidates = sorted(value for value in candidates if value <= total - length + 1e-9)
        pin = problems = None
        for value in candidates or [start]:
            # Round the ratio up so the pin never creeps back into its neighbour.
            pin = dict(name=name, ratio=min(1.0, math.ceil(value / total * 1e9) / 1e9) if total > 0 else 0.0, length=length)
            problems = self._leg_problems(leg_id, pins + [pin])
            if not problems:
                start = value
                break
        if problems:
            messagebox.showerror('Cannot add pin', problems[0] + '\nClick a free straight part of the leg and try again.', parent=self.root)
            return False
        settle_contact(pin, start)
        pins.append(pin)
        self._select_pin_object(leg_id, pin)
        self._commit_leg_layout('Added {} on leg {} at {:.3f} μm from the free end.'.format(pin['name'], leg_id, start))
        return True

    def delete_leg_pin(self, leg_id=None, index=None):
        if not self._leg_edit_ready():
            return False
        leg_id, index, pin = self._selected_pin(leg_id, index)
        if pin is None:
            self.status.set('Select a pin to delete.')
            return False
        self.leg_layout[leg_id].pop(index)
        self.leg_pin_selected = None
        self.leg_selected = leg_id
        left = len(self.leg_layout[leg_id])
        self._commit_leg_layout('Deleted {} from leg {}; {} pin{} left on this leg.'.format(
            pin['name'], leg_id, left, '' if left == 1 else 's'))
        return True

    def rename_leg_pin(self, leg_id, index, name):
        if not self._leg_edit_ready():
            return False
        leg_id, index, pin = self._selected_pin(leg_id, index)
        if pin is None:
            return False
        name = str(name or '').strip()
        if name == pin['name']:
            return True
        reason = self.leg_name_rejection(leg_id, name)
        if reason:
            messagebox.showerror('Pin name not allowed', reason, parent=self.root)
            self.status.set(reason)
            return False
        shared = sorted({leg for leg, pins in self.leg_layout.items() for i, other in enumerate(pins)
                         if other['name'] == name and (leg, i) != (leg_id, index)})
        if shared and not messagebox.askyesno(
                'Same pin name',
                'Pin name {} is already used on leg {}.\n\nEMX treats pins with the same name as one shorted '
                'terminal. Use the same name anyway?'.format(name, ', '.join(shared)), parent=self.root):
            return False
        old = pin['name']
        pin['name'] = name
        self._select_pin_object(leg_id, pin)
        self._commit_leg_layout('Renamed {} to {} on leg {}.'.format(old, name, leg_id) +
                                (' Same-named pins form one EMX terminal.' if shared else ''))
        return True

    def rename_leg_pin_dialog(self):
        leg_id, index, pin = self._selected_pin()
        if pin is None:
            return False
        name = simpledialog.askstring('Rename pin', 'New name for pin {} on leg {}:'.format(pin['name'], leg_id),
                                      initialvalue=pin['name'], parent=self.root)
        if name is None:
            return False
        return self.rename_leg_pin(leg_id, index, name)

    def set_leg_pin_geometry(self, leg_id, index, distance, length):
        """Move/resize a pin; ``distance`` is from the free end, both in μm."""
        if not self._leg_edit_ready():
            return False
        leg_id, index, pin = self._selected_pin(leg_id, index)
        leg = self._leg(leg_id)
        if pin is None or leg is None:
            return False
        try:
            distance, length = float(distance), float(length)
        except (TypeError, ValueError):
            distance = length = float('nan')
        total = leg['length']
        problem = None
        if not (math.isfinite(distance) and math.isfinite(length)):
            problem = 'Enter numeric distance and length in μm.'
        elif length <= 0 or distance < 0:
            problem = 'Length must be positive and the distance from the free end cannot be negative.'
        elif distance + length > total + 1e-9:
            problem = 'Pin {} ends {:.3f} μm from the free end, beyond leg {} ({:.3f} μm).'.format(
                pin['name'], distance + length, leg_id, total)
        if problem is None:
            candidate = dict(pin, ratio=round(min(1.0, distance / total), 9), length=length)
            others = [item for i, item in enumerate(self.leg_layout[leg_id]) if i != index]
            problems = self._leg_problems(leg_id, others + [candidate])
            problem = problems[0] if problems else None
        if problem:
            messagebox.showerror('Pin position not applied', problem, parent=self.root)
            self.status.set(problem)
            return False
        before = pin['ratio'] * total
        pin.update(ratio=candidate['ratio'], length=length)
        settle_contact(pin, distance, before)
        self._select_pin_object(leg_id, pin)
        self._commit_leg_layout('Pin {} now starts {:.3f} μm from the free end of {} ({:.3f} μm long, ratio {:.4f}).'.format(
            pin['name'], distance, leg_id, length, pin['ratio']))
        return True

    def _rename_from_entry(self):
        if self.leg_pin_selected:
            self.rename_leg_pin(*self.leg_pin_selected, self.leg_name_var.get())

    def _geometry_from_entries(self):
        if self.leg_pin_selected:
            self.set_leg_pin_geometry(*self.leg_pin_selected, self.leg_distance_var.get(), self.leg_length_var.get())

    def restore_leg_default(self, leg_id=None):
        if not self._leg_edit_ready():
            return False
        leg_id = leg_id or self.leg_selected
        if leg_id not in self.leg_layout and leg_id not in self.leg_default:
            self.status.set('Select a leg to restore.')
            return False
        if leg_id in self.leg_default:
            self.leg_layout[leg_id] = copy.deepcopy(self.leg_default[leg_id])
        else:
            self.leg_layout.pop(leg_id, None)
            leg_id = None
        self.leg_selected = leg_id or (self.leg_lines[0]['id'] if self.leg_lines else None)
        self.leg_pin_selected = None
        self._commit_leg_layout('Restored the default pin of leg {}.'.format(leg_id) if leg_id else
                                'Removed pins of a leg that no longer exists.')
        return True

    def restore_all_leg_defaults(self):
        if not self._leg_edit_ready():
            return False
        self.leg_layout = copy.deepcopy(self.leg_default)
        self.leg_pin_selected = None
        self._commit_leg_layout('Restored the default pin on every leg.')
        return True

    def restore_applied_leg_pins(self, confirm=True):
        """Outside the manager: drop the applied leg-pin layout (e.g. after an unknown-leg error)."""
        if self.generating or self.context_busy or self.preset_busy or not self.applied_design:
            return False
        if getattr(self, 'leg_mode', False):
            return self.restore_all_leg_defaults()
        if confirm and not messagebox.askyesno('Restore default pins',
                'Remove every custom leg pin and use one default pin at the end of each leg?', parent=self.root):
            return False
        model = self.applied_design.get('model')
        self.applied_design.pop('leg_pins', None)
        # Only the applied model's pins are restored; other models keep theirs.
        if self.current_model == model:
            self.leg_pins_draft = None
            if not self.dirty:
                self._save_body_draft()
            elif model in self.body_drafts:
                self.body_drafts[model]['leg_pins'] = None
        elif model in self.body_drafts:
            self.body_drafts[model]['leg_pins'] = None
        self.revision += 1
        self.preview_ok = False
        self._request_leg_preview()
        self.update_leg_status()
        self.status.set('Default leg pins restored; revalidating the applied design.')
        return True

    def _install_leg_info(self, payload):
        """Remember the legs reported with the latest applied preview."""
        if isinstance(payload, dict) and payload.get('leg_lines'):
            self.leg_lines = copy.deepcopy(payload['leg_lines'])
            self.leg_default = copy.deepcopy(payload.get('leg_default') or {})
            self.leg_grid = payload.get('leg_grid') or 0.001
            self.leg_reserved = list(payload.get('leg_reserved') or [])
        else:
            self.leg_lines, self.leg_default, self.leg_reserved = [], {}, []
        if getattr(self, 'leg_mode', False):
            if not self.leg_lines:
                self.exit_leg_mode()
            else:
                if not self._leg(self.leg_selected) and self.leg_selected not in self.leg_layout:
                    self.leg_selected = self.leg_lines[0]['id']
                if self.leg_pin_selected and self._selected_pin()[2] is None:
                    self.leg_pin_selected = None
                self._refresh_leg_panel()
        self.update_leg_status()

    def _request_leg_preview(self):
        if self.preview_busy:
            self.leg_preview_pending = True
            self.preview_state.set('Validating leg pin edits...')
        else:
            self.preview()

    def _flush_leg_preview(self):
        if getattr(self, 'leg_preview_pending', False) and self.applied_design and not self.preview_busy:
            self.leg_preview_pending = False
            self.preview()

    def _commit_leg_layout(self, message=None):
        """Write the working layout into the applied design and its draft, then revalidate."""
        stored = self._stored_layout(self.leg_layout)
        if stored:
            self.applied_design['leg_pins'] = copy.deepcopy(stored)
        else:
            self.applied_design.pop('leg_pins', None)
        self.leg_pins_draft = copy.deepcopy(stored)
        self._save_body_draft()
        self.dirty = False
        self.draft_status.set('Parameters applied')
        self.revision += 1
        self.preview_ok = False
        self._request_leg_preview()
        self._refresh_leg_panel()
        self.update_leg_status()
        self.update_controls()
        self.schedule_redraw()
        if message:
            self.status.set(message)

    def update_leg_status(self):
        stored = (self.applied_design or {}).get('leg_pins')
        variable = getattr(self, 'leg_status', None)
        if variable is None:
            return
        if not stored:
            text = 'Leg pins: default'
        else:
            effective = dict(getattr(self, 'leg_default', {}) or {})
            effective.update(stored)
            count = sum(len(pins) for pins in effective.values())
            text = 'Leg pins: custom · {} pin{}'.format(count, '' if count == 1 else 's')
            if leg_pins.requires_pin_mapping(stored):
                text += ' · EMX targets must name pins'
        leg_errors = [error for error in getattr(self, 'preview_errors', []) if str(error.get('code') or '').startswith('leg_pin_')]
        if leg_errors:
            text += ' · {} leg pin issue{}'.format(len(leg_errors), '' if len(leg_errors) == 1 else 's')
        variable.set(text)
        label = getattr(self, 'leg_status_label', None)
        if label is not None:
            label.grid() if stored or leg_errors else label.grid_remove()
        button = getattr(self, 'leg_restore_button', None)
        if button is not None:
            if stored and leg_errors and not getattr(self, 'leg_mode', False):
                button.grid()
            else:
                button.grid_remove()
        if getattr(self, 'leg_mode', False):
            info = []
            leg = self._leg(self.leg_selected)
            if leg:
                info.append('Leg {} · {} · {:.3f} μm long · {:.3f} μm wide'.format(leg['id'], leg['layer'], leg['length'], leg['width']))
                if self.leg_clicks.get(leg['id']) is not None:
                    info.append('Insert point {:.3f} μm from the free end.'.format(self.leg_clicks[leg['id']]))
            if leg_pins.requires_pin_mapping(stored):
                info.append('Pin names or counts differ from the defaults: EMX targets must name pins explicitly.')
            self.leg_info.set('\n'.join(info))

    def _refresh_leg_panel(self):
        tree = getattr(self, 'leg_tree', None)
        if tree is None:
            self.update_leg_status()
            return
        self.leg_tree_syncing = True
        try:
            tree.delete(*tree.get_children())
            names = self._all_pin_names()
            order = [leg['id'] for leg in self.leg_lines] + [leg for leg in self.leg_layout if not self._leg(leg)]
            for leg_id in order:
                leg = self._leg(leg_id)
                pins = self.leg_layout.get(leg_id, [])
                if leg:
                    text = '{}  ·  {}'.format(leg_id, leg['layer'])
                    tags = ('leg',)
                else:
                    text = '{}  ·  leg missing'.format(leg_id)
                    tags = ('missing',)
                tree.insert('', 'end', iid='leg:' + leg_id, text=text, open=True, tags=tags,
                            values=('L {:.2f}'.format(leg['length']) if leg else '',
                                    '{} pin{}'.format(len(pins), '' if len(pins) == 1 else 's'), ''))
                shown = self._port_kinds(leg_id)
                for index, pin in enumerate(pins):
                    port, problem = self._place(leg, pin) if leg else (None, True)
                    distance = port['leg_distance'] if port else pin['ratio'] * (leg or {}).get('length', 0)
                    shared = names.count(pin['name']) > 1
                    tag = 'problem' if problem else 'shared' if shared else 'pin'
                    tree.insert('leg:' + leg_id, 'end', iid='pin:{}:{}'.format(leg_id, index),
                                text=pin['name'] + (' (shared)' if shared else ''), tags=(tag,),
                                values=('{:.3f}'.format(distance), '{:.3f}'.format(pin['length']), shown.get(index, '')))
            font = tkfont.Font(root=tree, font=ttk.Style(tree).lookup('Treeview', 'font') or 'TkDefaultFont')
            longest = max([font.measure(pin['name'] + (' (shared)' if names.count(pin['name']) > 1 else ''))
                           for pins in self.leg_layout.values() for pin in pins] or [0])
            tree.column('#0', width=max(118, min(240, longest + 48)))              # the names are read, not cut
            target = ('pin:{}:{}'.format(*self.leg_pin_selected) if self.leg_pin_selected else
                      'leg:' + self.leg_selected if self.leg_selected else None)
            if target and tree.exists(target):
                tree.selection_set(target)
                tree.see(target)
            else:
                tree.selection_set(())
        finally:
            self.leg_tree_syncing = False
        self._fill_leg_editor()
        self.update_leg_status()
        self._update_leg_buttons()
        if getattr(self, 'preview3d', None) is not None:
            self.sync_3d_pin()

    def _fill_leg_editor(self):
        leg_id, _index, pin = self._selected_pin()
        if pin is None:
            for variable in (self.leg_name_var, self.leg_distance_var, self.leg_length_var, self.leg_port_var):
                variable.set('')
            return
        leg = self._leg(leg_id)
        port, _problem = self._place(leg, pin) if leg else (None, None)
        distance = port['leg_distance'] if port else pin['ratio'] * (leg or {}).get('length', 0)
        self.leg_name_var.set(pin['name'])
        self.leg_distance_var.set('{:.4g}'.format(round(distance, 6)))
        self.leg_length_var.set('{:.4g}'.format(round(pin['length'], 6)))
        self.leg_port_var.set(self._port_kinds(leg_id).get(_index, ''))

    def _port_kinds(self, leg_id):
        """{pin index: the EMX port it gets}, with the rule the layout applies (leg_pins.settle_contacts)."""
        rows = []
        for leg, pins in self.leg_layout.items():
            line = self._leg(leg)
            for index, pin in enumerate(pins):
                port = self._place(line, pin)[0] if line else None
                if port:
                    rows.append((leg, index, port))
        leg_pins.settle_contacts([port for _leg, _i, port in rows])
        return {index: PORT_KINDS['bottom'] if port.get('contact') == 'bottom' else
                PORT_KINDS[None] if port['leg_distance'] <= 1e-9 else 'Leg side' for leg, index, port in rows if leg == leg_id}

    def set_leg_pin_port(self, kind):
        """Leg end or from below, for the selected pin at the free end of its leg."""
        leg_id, _index, pin = self._selected_pin()
        if pin is None or not self._leg_edit_ready():
            return False
        port = self._place(self._leg(leg_id), pin)[0] if self._leg(leg_id) else None
        if not port or port['leg_distance'] > 1e-9 or kind not in PORT_CHOICES:
            self._fill_leg_editor()
            return False
        if kind == PORT_KINDS['bottom']:
            pin['contact'] = 'bottom'
        else:
            pin.pop('contact', None)
        self._select_pin_object(leg_id, pin)
        self._commit_leg_layout('Pin {}: EMX port {}.'.format(pin['name'], kind.lower()))
        return True

    def _update_leg_buttons(self):
        if not hasattr(self, 'leg_add_button'):
            return
        busy = self.generating or self.context_busy or self.preset_busy
        pin = self._selected_pin()[2] is not None
        leg = self._leg(self.leg_selected) is not None
        states = {self.leg_add_button: leg, self.leg_delete_button: pin, self.leg_rename_button: pin,
                  self.leg_move_button: pin, self.leg_restore_leg_button: bool(self.leg_selected),
                  self.leg_restore_all_button: True}
        for button, enabled in states.items():
            button.configure(state='normal' if enabled and not busy else 'disabled')
        for entry in self.leg_entries:
            entry.configure(state='normal' if pin and not busy else 'disabled')
        if hasattr(self, 'leg_port_box'):
            leg_id, _index, chosen = self._selected_pin()
            port = self._place(self._leg(leg_id), chosen)[0] if chosen is not None and self._leg(leg_id) else None
            self.leg_port_box.configure(state='readonly' if port and port['leg_distance'] <= 1e-9 and not busy else 'disabled')

    def _leg_tree_selected(self, _event=None):
        if self.leg_tree_syncing:
            return
        selection = self.leg_tree.selection()
        if not selection:
            return
        parts = selection[0].split(':')
        if parts[0] == 'pin':
            self.leg_selected, self.leg_pin_selected = parts[1], (parts[1], int(parts[2]))
        else:
            self.leg_selected, self.leg_pin_selected = parts[1], None
        self._fill_leg_editor()
        self.update_leg_status()
        self._update_leg_buttons()
        self.schedule_redraw()

    def _world(self, cx, cy):
        scale = self.scale()
        return (self.view[0] + (cx - self.canvas.winfo_width() / 2) / scale,
                self.view[1] - (cy - self.canvas.winfo_height() / 2) / scale)

    def _leg_visible(self, leg):
        return self.layer_visible.get(leg['layer'], True)

    def leg_pin_regions(self):
        """Canvas rectangles of every placeable pin, enlarged to stay clickable."""
        regions = []
        for leg in self.leg_lines:
            if not self._leg_visible(leg):
                continue
            for index, pin in enumerate(self.leg_layout.get(leg['id'], [])):
                port, problem = self._place(leg, pin)
                if problem:
                    continue
                x0, y0 = self.xy(*port['bbox'][0])
                x1, y1 = self.xy(*port['bbox'][1])
                x0, x1 = min(x0, x1), max(x0, x1)
                y0, y1 = min(y0, y1), max(y0, y1)
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                half_x = max((x1 - x0) / 2, LEG_PIN_MIN_PIXELS / 2)
                half_y = max((y1 - y0) / 2, LEG_PIN_MIN_PIXELS / 2)
                regions.append(dict(leg=leg['id'], index=index, name=pin['name'], port=port,
                                    region=(cx - half_x, cy - half_y, cx + half_x, cy + half_y), point=(cx, cy)))
        return regions

    def leg_hit(self, cx, cy):
        """('pin', leg, index) / ('leg', leg, distance from free end) / None."""
        if not self.view or not getattr(self, 'leg_lines', None):
            return None
        best = None
        for region in self.leg_pin_regions():
            x0, y0, x1, y1 = region['region']
            if x0 - 3 <= cx <= x1 + 3 and y0 - 3 <= cy <= y1 + 3:
                area = (x1 - x0) * (y1 - y0)
                if best is None or area < best[0]:
                    best = (area, region)
        if best:
            return ('pin', best[1]['leg'], best[1]['index'])
        x, y = self._world(cx, cy)
        tolerance = 4 / max(self.scale(), 1e-9)
        nearest = None
        for leg in self.leg_lines:
            if not self._leg_visible(leg):
                continue
            projected = leg_project(leg, x, y)
            if projected and projected[0] <= leg['width'] / 2 + tolerance and (nearest is None or projected[0] < nearest[0]):
                nearest = (projected[0], leg, projected[1])
        if nearest:
            return ('leg', nearest[1]['id'], min(max(nearest[2], 0.0), nearest[1]['length']))
        return None

    def leg_canvas_click(self, cx, cy):
        hit = self.leg_hit(cx, cy)
        if hit and hit[0] == 'pin':
            self.leg_selected, self.leg_pin_selected = hit[1], (hit[1], hit[2])
            pin = self.leg_layout[hit[1]][hit[2]]
            self.status.set('Pin {} on leg {} selected. Delete removes it; double-click renames it.'.format(pin['name'], hit[1]))
        elif hit:
            self.leg_selected, self.leg_pin_selected = hit[1], None
            self.leg_clicks[hit[1]] = round(hit[2], 6)
            self.status.set('Leg {} selected; insert point {:.3f} μm from the free end. Add pin places a 1 μm pin there.'.format(hit[1], hit[2]))
        else:
            self.leg_pin_selected = None
        self._refresh_leg_panel()
        self.schedule_redraw()
        return hit

    def _draw_leg_overlay(self, canvas, width, height, scale):
        # Drawn first so pin labels stay on top of it.
        canvas.create_text(14, 14, anchor='nw', text='Editing leg pins',
                           fill=LEG_PIN_COLOR, font=getattr(self, 'canvas_font', ('liberation sans', 10)), tags=('leg_banner',))
        ids = {leg['id'] for leg in self.leg_lines}
        for port in (self.geometry or {}).get('ports', []):
            if port.get('custom_leg_pin') or port.get('name') in ids or not self._bounds_valid(port.get('bbox')):
                continue
            if not self.layer_visible.get(port.get('layer', ''), True):
                continue
            x0, y0 = self.xy(*port['bbox'][0])
            x1, y1 = self.xy(*port['bbox'][1])
            color = dim_color('#95b3cb')
            canvas.create_rectangle(x0, y1, x1, y0, outline=color, width=1, tags=('port', 'dimmed'))
            canvas.create_text((x0 + x1) / 2, min(y0, y1) - 6, text=port.get('name', ''), fill=color,
                               font=PIN_LABEL_FONT, tags=('port_label', 'dimmed'))
        for leg in self.leg_lines:
            if not self._leg_visible(leg):
                continue
            points = [value for point in leg['centerline'] for value in self.xy(*point)]
            line_width = max(2.0, leg['width'] * scale)
            selected = leg['id'] == self.leg_selected
            if selected:
                canvas.create_line(*points, width=line_width + 6, fill=LEG_SELECTED_COLOR, capstyle='projecting',
                                   joinstyle='miter', tags=('leg_selected', 'leg:' + leg['id']))
            canvas.create_line(*points, width=line_width, fill=self.layer_color(leg['layer']), capstyle='butt',
                               joinstyle='miter', tags=('leg', 'leg:' + leg['id']))
            ex, ey = self.xy(*leg['centerline'][-1])
            canvas.create_oval(ex - 3, ey - 3, ex + 3, ey + 3, fill=LEG_SELECTED_COLOR if selected else '#d9e6ee',
                               outline='', tags=('leg_end', 'leg:' + leg['id']))
            click = self.leg_clicks.get(leg['id'])
            if click is not None:
                px, py = self.xy(*leg_point(leg, click))
                canvas.create_line(px - 7, py, px + 7, py, fill=LEG_CLICK_COLOR, width=2, tags=('leg_click',))
                canvas.create_line(px, py - 7, px, py + 7, fill=LEG_CLICK_COLOR, width=2, tags=('leg_click',))
        regions = self.leg_pin_regions()
        for region in regions:
            selected = self.leg_pin_selected == (region['leg'], region['index'])
            x0, y0, x1, y1 = region['region']
            canvas.create_rectangle(x0, y0, x1, y1, outline=LEG_PIN_SELECTED if selected else LEG_PIN_COLOR,
                                    width=3 if selected else 2, fill=LEG_PIN_COLOR,
                                    stipple='gray50' if selected else 'gray25',
                                    tags=('leg_pin', 'leg_pin:{}:{}'.format(region['leg'], region['index'])) +
                                         (('leg_pin_selected',) if selected else ()))
        label_boxes = []
        boxes = [region['region'] for region in regions]
        for region in regions:
            selected = self.leg_pin_selected == (region['leg'], region['index'])
            color = LEG_PIN_SELECTED if selected else LEG_PIN_COLOR
            label = canvas.create_text(*region['point'], text=region['name'], fill=color,
                                       font=('liberation sans', -11, 'bold'), tags=('leg_pin_label',))
            box = canvas.bbox(label)
            if not box:
                continue
            dx, dy, placed, _frameless = pin_label_offset(region, box, boxes, label_boxes, width, height)
            canvas.move(label, dx, dy)
            label_boxes.append(placed)
            background = canvas.create_rectangle(*placed, fill='#1d0f1a', outline=color, tags=('leg_pin_label',))
            canvas.tag_lower(background, label)

    def validate_imported(self, source):
        if not isinstance(source, dict):
            raise ValueError('The design file must contain a JSON object.')
        schema = source.get('schema')
        if schema not in (None, 'tfgen.design.v1', 'tfgen.design.v2') or source.get('version') not in (None, 1, 2):
            raise ValueError('Unsupported design file version.')
        self.import_notice = ''
        minimal = schema is None and 'design' not in source and isinstance(source.get('model'), str)
        if minimal:
            if not self.context:
                raise ValueError('Load a target library and technology first.')
            design, cell_missing = self._minimal_import(source)
        else:
            cell_missing = False
            design = source.get('design', source)
        if not isinstance(design, dict) or not isinstance(design.get('parameters'), dict) or not isinstance(design.get('layers'), dict):
            raise ValueError('Missing complete parameters / layers fields.')
        if not self.context:
            raise ValueError('Load a target library and technology first.')
        model = design.get('model', LEGACY_MODEL)
        if schema == 'tfgen.design.v2' and 'model' not in design:
            raise ValueError('A v2 design must explicitly identify its model.')
        legacy = schema == 'tfgen.design.v1' or 'model' not in design
        if legacy and model != LEGACY_MODEL:
            raise ValueError('Legacy v1 files only support %s.' % LEGACY_MODEL)
        design = copy.deepcopy(design)
        migrated = model in LEGACY_MODELS
        if migrated:
            required = pack_required(model)
            if required is not None:
                raise required
            # A former model id: the structure that draws it now migrates it (its pack's migrate_design).
            # Completeness is checked against the former schema first.
            for name in ('pgs_enabled', 'ring_enabled'):
                design['parameters'].setdefault(name, True)
            legacy_required = structure_rules.hook(LEGACY_MODELS[model], 'legacy_required')
            if legacy and legacy_required is not None:
                required = list(legacy_required(design['parameters']))
            else:
                import geometry
                required = [field['name'] for field in geometry.PARAMETER_SCHEMA if not field.get('optional') or field.get('auto')]
            required = [name for name in required if shielding_parameter_active(name, design['parameters'])]
            missing = [name for name in required if name not in design['parameters']]
            if missing:
                raise ValueError('Missing required parameters: ' + ', '.join(missing))
            design = migrate_design(design, strict=True)
            if design.get('model') in LEGACY_MODELS:
                raise ValueError('Unsupported implicit-transformer routing variant.')
            model = design['model']
            notice = structure_rules.hook(model, 'migration_notice')
            self.import_notice = notice(design) if notice else ''
        if model not in self.models:
            raise ValueError('Structure %s is not available. %s' % (model, missing_pack(model)))
        for name in ('pgs_enabled', 'ring_enabled'):
            design['parameters'].setdefault(name, True)
        fill_former_extents(design['parameters'])
        defaults = self.models[model].get('defaults', {})
        for name, entry in self.schema_for(model).items():
            if name in SHARED_KEYS or not (entry.get('import_default') or name in TAP_SWITCHES + ('rule_policy',)):
                continue
            if name not in design['parameters']:
                design['parameters'][name] = import_default_value(
                    model, entry, design['parameters'], defaults.get(name, entry.get('default')))
        if not migrated:
            # Only the parameters the selected style/placement uses are required.
            required = [name for name, entry in self.schema_for(model).items()
                        if not entry.get('optional') and field_applies(entry, design['parameters'])]
            required = [name for name in required if shielding_parameter_active(name, design['parameters'])]
            missing = [name for name in required if name not in design['parameters']]
            if missing:
                raise ValueError('Missing required parameters: ' + ', '.join(missing))
        if legacy:
            library = next((entry for entry in self.context['libraries'] if entry['name'] == design.get('library')), {})
            defaults = library.get('model_default_layers', {}).get(model, library.get('default_layers', {}))
            for role in ['ground_route']:
                if role not in design['layers'] and role in defaults:
                    design['layers'][role] = defaults[role]
        import backend
        normalized = backend.normalize_design(design)
        errors = [error for error in self.local_errors(normalized) if not (cell_missing and error.get('part') == 'cell')]
        if errors:
            raise ValueError(errors[0]['message'])
        return normalized

    def _minimal_import(self, source):
        """Accept {"model", "parameters", "layers"} (µm), e.g. a joint-optimization result.

        No schema/library/cell is required: a missing library uses the current one, a missing cell is
        left for the user, missing parameters take the model defaults (listed), unknown ones are errors.
        """
        model = source['model']
        if model in LEGACY_MODELS:
            # A former model id -> the structure that draws it now (its pack migrates it).
            source = migrate_design(copy.deepcopy(source), strict=True)
            model = source['model']
        if model not in self.models:
            raise ValueError('Structure %s is not available. %s' % (model, missing_pack(model)))
        parameters = source.get('parameters')
        layers = source.get('layers', {})
        if not isinstance(parameters, dict) or not isinstance(layers, dict):
            raise ValueError('Parameters and layers must be JSON objects.')
        schema = self.schema_for(model)
        unknown = sorted(name for name in parameters if name not in schema)
        if unknown:
            raise ValueError('Unknown parameters for {}: {}'.format(model, ', '.join(unknown)))
        roles = set(self.model_roles(model))
        unknown_roles = sorted(role for role in layers if role not in roles)
        if unknown_roles:
            raise ValueError('Unknown layer roles for {}: {}'.format(model, ', '.join(unknown_roles)))
        library = source.get('library') or (self.vars['library'].get() if 'library' in self.vars else '')
        if not library:
            raise ValueError('Select a target library before importing parameters.')
        if not any(entry['name'] == library for entry in self.context.get('libraries', [])):
            raise ValueError('The target library {} is not loaded.'.format(library))
        defaults = self.models[model].get('defaults', {})
        design = dict(model=model, library=library, cell=source.get('cell') or '',
                      parameters=copy.deepcopy(parameters), layers=copy.deepcopy(layers))
        if source.get('leg_pins') is not None:
            # custom leg pins are part of the design (EMX ports): kept, validated by backend.normalize_design
            design['leg_pins'] = copy.deepcopy(source['leg_pins'])
        filled = []
        for name, entry in schema.items():
            if name not in design['parameters']:
                design['parameters'][name] = copy.deepcopy(import_default_value(
                    model, entry, design['parameters'], defaults.get(name, entry.get('default'))))
                filled.append(name)
        entry = next(item for item in self.context.get('libraries', []) if item['name'] == library)
        import backend
        # Same function as preview/API/campaign: the metals follow the leg
        # placement (same-side paired keeps the former implicit defaults).
        filled_map = backend.fill_layers(entry, model, design['parameters'], design['layers'], self.model_roles(model))
        design['layers'].update(filled_map)
        filled_layers = ['{}={}'.format(role, metal) for role, metal in filled_map.items()]
        notes = ['Imported {} parameters into {}.'.format(len(parameters), library)]
        if filled:
            notes.append('Defaults used for: ' + ', '.join(filled) + '.')
        if filled_layers:
            notes.append('Library default metals: ' + ', '.join(filled_layers) + '.')
        if not source.get('cell'):
            notes.append('Enter a cell name, then select Apply.')
        self.import_notice = ' '.join(notes)
        return design, not source.get('cell')

    def _handoff_source(self, source):
        """ds.flux_handoff.v1 -> (minimal design source for validate_imported, original design, ds_handoff).

        Only ``design`` draws geometry.  Parameters / roles the model does not have are left out here and listed in
        the import report (``dropped``); a suggested library that is not loaded gives way to the current one."""
        import ds_handoff
        design, handoff = ds_handoff.unwrap(source)
        model = design['model']
        if model not in self.models:
            raise ValueError('Structure %s is not available. %s' % (model, missing_pack(model)))
        schema = self.schema_for(model)
        roles = set(self.model_roles(model))
        self.handoff_sizes_from = self.handoff_ring = None
        if ds_handoff.geometry_free(design, handoff, schema):
            # DS sends no geometry: the sizes are the user's own draft of this structure, else its defaults
            own = None
            if model == self.current_model and self.vars:
                own = {key: self.vars[key].get() for key in schema if key in self.vars and key not in SHARED_KEYS}
            elif (self.body_drafts.get(model) or {}).get('parameters'):
                own = self.body_drafts[model]['parameters']
            given = {k: v for k, v in design['parameters'].items() if not ds_handoff.is_size_field(schema.get(k))}
            design['parameters'], taken = ds_handoff.complete_sizes(given, schema, own, self.models[model].get('defaults'))
            self.handoff_sizes_from = 'your draft' if taken else 'structure defaults'
        parameters = {}
        for key, value in design['parameters'].items():
            if key not in schema:
                continue
            if isinstance(value, str) and schema[key].get('type', 'float') in ('float', 'int'):
                try:
                    number = float(value)           # "7.5" from a JSON writer: the number (reported as coerced)
                    value = int(number) if schema[key].get('type') == 'int' and number.is_integer() else number
                except ValueError:
                    pass
            parameters[key] = value
        minimal = dict(model=model, parameters=parameters,
                       layers={r: m for r, m in (design.get('layers') or {}).items() if r in roles})
        if self.bound_library and self.library:
            # the bound workspace library's technology decides the metals: one it does not have is replaced by the
            # library's own choice (apply_design reports it in import_report['warnings'])
            names = {layer.get('name') for layer in self.library.get('layers', [])}
            minimal['layers'] = {r: m for r, m in minimal['layers'].items() if m in names}
        loaded = [entry['name'] for entry in (self.context or {}).get('libraries', [])]
        if design.get('library') in loaded:
            minimal['library'] = design['library']
        if design.get('cell'):
            minimal['cell'] = design['cell']
        if design.get('leg_pins') is not None:
            minimal['leg_pins'] = copy.deepcopy(design['leg_pins'])
        return minimal, design, handoff

    def apply_design(self, source):
        """Load a single-model preset into draft controls; never commit geometry.

        Also takes a DS hand-off package (ds.flux_handoff.v1, docs/FLUX_API.md 12.3).  ``self.import_report`` lists
        what the draft did not take as given (dropped / coerced / filled) and the digest of the loaded design."""
        if self.generating:
            raise ValueError('Wait for generation to finish before loading a design.')
        import backend
        import ds_handoff
        handoff = None
        if ds_handoff.is_handoff(source):
            source, original, handoff = self._handoff_source(source)
        else:
            original = source.get('design', source) if isinstance(source, dict) else {}
            original = original if isinstance(original, dict) else {}
        design = self.validate_imported(source)
        if handoff is not None and self.handoff_sizes_from:
            design['parameters'], self.handoff_ring = backend.fit_linked_ring(self.library, design['parameters'], design['layers'])
        was_suspended = self.suspended
        self.suspended = True
        try:
            self.switch_model(design['model'], mark_dirty=False)
            self.configure_library(design['library'], desired_layers=design['layers'])
            for role, metal in getattr(self, 'auto_metals', {}).items():
                # a metal the file names stays as it is; else the check starts from the library default
                metal.set_auto(role not in ((source.get('design', source) or {}).get('layers') or {}))
                if metal.active() and self.library:
                    metal.start = backend.model_layer_defaults(self.library, design['model'], design['parameters']).get(role) or ''
            # a normalized design leaves out some fields at their default: they do not keep the former draft's value
            absent = {key: None if entry.get('optional') else entry.get('default') for key, entry in self.schema_for().items()
                      if key not in design['parameters'] and key not in SHARED_KEYS and key in self.vars}
            for key, value in list(absent.items()) + list(design['parameters'].items()):
                if key in self.schema_for():
                    self.vars[key].set('' if value is None else value)
            self.spine_follow.set(design['parameters'].get('pgs_spine_width') is None)
            self.vars['cell'].set(design['cell'])
            self.vars['structure'].set(self._structure_value(design['model'], design.get('structure')))
            self.leg_pins_draft = copy.deepcopy(design.get('leg_pins'))
            self.requested_style, self.fallback_values = {}, {}
            self._save_body_draft()
        finally:
            self.suspended = was_suspended
        self.invalidate()
        applied = self.collect_design()
        model = design['model']
        self.import_report = ds_handoff.import_report(original, set(self.schema_for(model)),
                                                      set(self.model_roles(model)), design, applied)
        # the hand-off travels with this draft into candidate.json / job.json; a plain design file ends it
        self.ds_handoff = handoff
        self.ds_handoff_base = copy.deepcopy(applied) if handoff is not None else None
        # everything DS gave, whatever the model: a later model switch reads the roles / parameters it has
        self.ds_given_layers = copy.deepcopy(original.get('layers') or {}) if handoff is not None else None
        self.ds_given_parameters = copy.deepcopy(original.get('parameters') or {}) if handoff is not None else None
        self.ds_given_model = original.get('model') if handoff is not None else None
        self.ds_given_leg_pins = copy.deepcopy(original.get('leg_pins')) if handoff is not None else None
        # the saved drafts of the models as they are when DS's design arrives: immutable (deep copies), so that edits
        # made later in the session never become the hand-off baseline
        self.ds_import_drafts = ({m: dict(parameters=copy.deepcopy(d.get('parameters')),
                                          layers=copy.deepcopy(d.get('layers')) if d.get('provenance') ==
                                          library_provenance(self.library) else {},
                                          leg_pins=copy.deepcopy(d.get('leg_pins')))
                                  for m, d in self.body_drafts.items() if m != model} if handoff is not None else None)
        if handoff is not None:
            self.import_report['ds_handoff'] = dict(id=handoff.get('id'), magnet=handoff.get('magnet'),
                                                    realized_design_sha256=handoff.get('realized_design_sha256'))
            if getattr(self, 'handoff_sizes_from', None):
                self.import_report['sizes_from'] = self.handoff_sizes_from
                if self.handoff_ring:
                    self.import_report['ring_width'] = self.handoff_ring       # widened for the PGS-to-ring link
        self._workspace_lock_warnings(original, applied, model, handoff is not None)
        return self.import_report

    def _workspace_lock_warnings(self, original, applied, model, is_handoff):
        """A bound workspace library fixes the technology: metals a DS hand-off gave that its stack does not have
        were replaced by that library's (``configure_library``).  Say so: ``import_report['warnings']`` (role, given,
        used), the warnings table and the status bar.  Only adds a ``warnings`` list to the report; no field changes."""
        self.workspace_warnings = []
        if not is_handoff or not self.bound_library or not self.library:
            return
        tech = self.library.get('technology')
        tech = tech.get('name', tech.get('library')) if isinstance(tech, dict) else tech
        found = workspace_library.conflict_warnings((original or {}).get('layers'), applied.get('layers'),
                                                    set(self.model_roles(model)), tech, self.bound_library)
        given_library = (original or {}).get('library')
        if given_library and given_library != self.bound_library:
            found.append(dict(code='library_conflict_workspace', role=None, given=given_library, used=self.bound_library,
                              library=self.bound_library, technology=tech,
                              message='The hand-off named library {} but workspace library {} is bound; '
                                      'the design is written there.'.format(given_library, self.bound_library)))
        if not found:
            return
        self.import_report['warnings'] = copy.deepcopy(found)
        self.workspace_warnings = [dict(part='library', code=w['code'], message=w['message'], fields=[]) for w in found]
        self.render_messages([], [])

    def export_design(self):
        design = self.collect_design()
        if self.local_errors(design):
            self.status.set('Correct invalid draft parameters before exporting.')
            return
        design = self._with_named_metals(design)
        filename = filedialog.asksaveasfilename(parent=self.root, title='Export RF layout parameters', initialdir=str(ROOT),
                                              initialfile=design['cell'] + '.json', defaultextension='.json',
                                              filetypes=[('JSON design files', '*.json')])
        if not filename:
            return
        try:
            destination = Path(filename)
            if destination.exists():
                backup = destination.with_name(destination.name + '.bak-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
                backup.write_bytes(destination.read_bytes())
            from backend import public_source_context
            from flux_export import design_file
            destination.write_bytes(design_file(design, public_source_context(self.source_context)))
            self.status.set('Design file saved: ' + filename)
        except Exception as exc:
            self.status.set('Export failed: ' + str(exc))

    def import_design(self):
        filename = filedialog.askopenfilename(parent=self.root, title='Load RF layout parameters', initialdir=str(ROOT), filetypes=[('JSON design files', '*.json')])
        if not filename:
            return
        self.load_design_file(filename)

    def _show_waiting_design(self, data, name):
        """A design / hand-off file arrived before a library with a PDK is bound: show its parameters in the draft
        first, then say what is missing.  Layers and the layout are applied when the library is loaded (the file is
        kept as ``pending_design`` and loaded then)."""
        import ds_handoff
        design = data
        try:
            if ds_handoff.is_handoff(data):
                design, _ = ds_handoff.unwrap(data)
            elif isinstance(data, dict) and isinstance(data.get('design'), dict):
                design = data['design']
        except ValueError:
            design = None
        params = design.get('parameters') if isinstance(design, dict) else None
        model = design.get('model') if isinstance(design, dict) else None
        shown = []
        if isinstance(params, dict):
            self._ensure_models()
            was_suspended = self.suspended
            self.suspended = True
            try:
                try:
                    if model in self.models and model != self.current_model:
                        self.switch_model(model, mark_dirty=False)
                except Exception:                 # noqa: BLE001 - the form stays as it is; the summary below still names it
                    pass
                schema = self.schema_for()
                for key, value in params.items():
                    if key in schema and key in self.vars:
                        try:
                            self.vars[key].set('' if value is None else value)
                            shown.append(key)
                        except Exception:         # noqa: BLE001
                            pass
            finally:
                self.suspended = was_suspended
        missing = []
        if not self.context or not self.library:
            missing.append('a design library (Load library)')
        if not (self.library or {}).get('available'):
            missing.append('its PDK technology')
        text = ('Design {}: {} parameter(s) of {} shown in the draft. Missing: {}. Bind them (Load library); layers '
                'and the layout are applied then.').format(
            name, len(shown), model or 'the design', ' and '.join(missing) or 'a usable library')
        self.status.set(text)
        try:
            self.render_messages([], [dict(part='library', message='Waiting for ' + ' and '.join(missing), fields=['library'])])
        except Exception:                          # noqa: BLE001
            pass
        self.waiting_design_shown = shown

    def load_design_file(self, filename, at_start=False):
        """Menu Load JSON and ``app.py --design FILE``: one path (apply_design).  Returns the import report or None."""
        try:
            source = Path(filename)
            if source.stat().st_size > 524288:
                raise ValueError('The design file exceeds 512 KB.')
            data = json.loads(source.read_text(encoding='utf-8'), parse_constant=reject_constant)
            if not self.context or not (self.library or {}).get('available'):
                # no library / technology bound yet: keep the file, apply it once a library is loaded
                self.pending_design = str(source)
                self._show_waiting_design(data, source.name)
                return None
            report = self.apply_design(data)
            notice = getattr(self, 'import_notice', '')
            extra = []
            if report and report.get('dropped'):
                extra.append('Not used: ' + ', '.join(report['dropped']) + '.')
            if report and report.get('coerced'):
                extra.append('Adjusted: ' + ', '.join(sorted(report['coerced'])) + '.')
            for item in (report or {}).get('warnings') or []:
                extra.append('Warning: ' + item['message'])
            if report and report.get('sizes_from'):
                extra.append('DS sent no geometry: sizes from {}.'.format(report['sizes_from']))
            if at_start and report and report.get('ds_handoff') and not self.local_errors(self.collect_design()):
                # a DS hand-off opens ready to look at: apply it (preview only; Generate stays a separate step)
                self.apply_parameters()
                self.status.set(' '.join([notice] + extra + ['DS hand-off applied. Check the preview, then select '
                                                             'Generate layout.']).strip())
                self.kept_status = self.status.get()
                return report
            self.status.set(' '.join([notice] + extra + ['Design loaded.']).strip())
            if extra:                              # what the import changed stays readable until the next edit
                self.kept_status = self.status.get()
            return report
        except Exception as exc:
            self.status.set('Load failed: ' + str(exc))
            return None

    def render_presets(self, presets):
        names = [preset if isinstance(preset, str) else preset.get('name', '') for preset in presets if isinstance(preset, (str, dict))]
        self.preset_names = [name for name in names if name]

    def save_preset(self):
        if self.preset_busy or self.generating:
            return
        name = self.vars['preset_name'].get().strip()
        if not re.fullmatch(r'[\w \-]{1,64}', name):
            self.status.set('Preset names allow letters, digits, spaces, underscores and hyphens, up to 64 characters.')
            return
        design = self.collect_design()
        errors = self.local_errors(design)
        if errors:
            self.render_messages(errors)
            self.status.set('Correct invalid parameters before saving the preset.')
            return
        design = self._with_named_metals(design)
        self.preset_busy = True
        self.submit('save_preset', name, design)
        self.update_controls()

    def load_preset(self):
        if self.preset_busy or self.generating:
            return
        name = self.vars['preset'].get()
        if not name:
            self.status.set('Select a saved preset first.')
            return
        self.preset_busy = True
        self.submit('load_preset', name)
        self.update_controls()

    def close(self):
        emx_page = getattr(self, 'emx_page', None)
        if emx_page is not None and emx_page.is_running:
            if self.close_pending or messagebox.askyesno('EMX campaign in progress',
                    'Cancel this campaign and close after its owned jobs stop? Completed layouts, logs and SNP files are retained.',
                    parent=self.root):
                self.close_pending = True
                self.status.set('Closing: waiting for this campaign and any native write to finish.')
                emx_page.request_close(self.close)
            return
        passive_page = getattr(self, 'passive_page', None)
        if passive_page is not None and passive_page.is_running:
            if self.close_pending or messagebox.askyesno('Passive_TOP run in progress', 'Stop this run and close? Finished files are kept.', parent=self.root):
                self.close_pending = True
                self.status.set('Closing: waiting for the Passive_TOP run to stop.')
                passive_page.request_close(self.close)
            return
        if self.generating or self.context_busy:
            title = 'Generation in progress' if self.generating else 'Technology read in progress'
            prompt = 'Layout writing is still in progress. Close after this write and verification finish?' if self.generating else 'Technology reading is still in progress. Close after this read finishes?'
            if self.close_pending or messagebox.askyesno(title, prompt + '\nSelect No to keep the window open.', parent=self.root):
                self.close_pending = True
                self.status.set('Close requested. Waiting for the current task to finish.')
            return
        self.destroy()

    def destroy(self):
        emx_page = getattr(self, 'emx_page', None)
        if emx_page is not None:
            if emx_page.is_running:
                self.close()
                return
            emx_page.destroy()
        passive_page = getattr(self, 'passive_page', None)
        if passive_page is not None:
            passive_page.destroy()
        self._cancel_3d_callbacks()
        self.cancel_pending_callbacks()
        self.closed = True
        self.tasks.put(None)
        self.root.destroy()


def read_launch_context(filename):
    source = Path(filename).expanduser()
    if not source.is_absolute():
        source = Path(os.environ.get('TFGEN_LAUNCH_CWD') or Path.cwd()) / source
    if source.stat().st_size > 524288:
        raise ValueError('The layout context file exceeds 512 KB.')
    context = json.loads(source.read_text(encoding='utf-8'), parse_constant=reject_constant)
    if not isinstance(context, dict) or context.get('schema') != 'tfgen.layout.context.v1':
        raise ValueError('Unsupported layout context schema.')
    if not all(isinstance(context.get(key), str) and context[key] and len(context[key]) <= 4096
               for key in ('library', 'cell', 'view', 'workspace')):
        raise ValueError('Layout context requires library, cell, view and workspace strings.')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', context['library']):
        raise ValueError('Invalid source library name.')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', context['cell']):
        raise ValueError('Invalid source cell name.')
    return context


def restore_font_environment(environ=os.environ):
    """The Tk libraries borrowed for smooth fonts (scripts/tk_fonts.py) are loaded now: child processes must not
    inherit them."""
    for key, value in json.loads(environ.pop('FLUX_TK_RESTORE', '') or '{}').items():
        if value is None:
            environ.pop(key, None)
        else:
            environ[key] = value


def main(argv=None, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description='Flux Studio: RF passive layouts and EM simulation')
    parser.add_argument('--context', metavar='JSON', help='Bind the source library and cell from a Virtuoso layout context file.')
    parser.add_argument('--design', metavar='FILE', help='Load a design file (tfgen.design.v1/v2, minimal JSON or a DS '
                        'hand-off ds.flux_handoff.v1) into the draft, as Load JSON does; applied once a library is bound.')
    parser.add_argument('--technology', metavar='FILE', help='Work without Cadence: take the metals and rules from a '
                        'technology file (flux.technology.v1, docs/TECHNOLOGY.md); "example" is the bundled one.')
    parser.add_argument('--example', action='store_true', help='The same as --technology example (no EDA tools needed).')
    parser.add_argument('--interface', metavar='FILE', help='Open an interface file (vco.interface.v1) on the Passive_TOP page.')
    parser.add_argument('--profile', metavar='FILE', help='Open a run profile (flux.flow.profile.v1) on the Passive_TOP page: interface, '
                        'library or technology, EMX settings and results folder.  Nothing starts by itself.')
    parser.add_argument('--command-wrapper', metavar='CMD', help='Prefix for external native commands (EMX, strmout, EM solver, '
                        'job submission, Virtuoso, Spectre): shell string or JSON array, placeholder {resource}, prefix used verbatim; also VCO_COMMAND_WRAPPER.')
    args = parser.parse_args(argv)
    if args.command_wrapper is not None:
        import command_hook
        command_hook.configure(args.command_wrapper)
    context = None
    if args.context:
        try:
            context = read_launch_context(args.context)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    flux_version.producer()         # the version this window runs, before its folder can change
    root = tk.Tk()
    restore_font_environment()
    application = TransformerApp(root, launch_context=context, technology=args.technology or ('example' if args.example else None))
    if args.design:
        root.after(0, application.load_design_file, args.design, True)      # at_start: a hand-off is applied
    if args.profile or args.interface:
        root.after(0, application.open_passive_top, args.interface, args.profile)
    root.mainloop()


if __name__ == '__main__':
    main()
