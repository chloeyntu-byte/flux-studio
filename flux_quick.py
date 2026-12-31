"""flux_api.quick_model: the model fitter's quick model of one Flux design (docs/FLUX_API.md 12.2).

Wraps ``modelpack.quick.netmodel.model(structure, params, f_hz=None, legs=None, f0=None, sense=None, pack=None,
layers=None, name=None, gate=None)`` (fmp M1, result ``fmp.quick_model.v1``).  Flux turns the design into structure
+ params (the realized, normalized design), derives the winding sense from the port layout and the legs from the
drawn pins, adds ``design_sha256`` (flux_api.design_digest) and the Flux version.  Never raises: every failure is a
``status`` (fmp: ok / fit_gate_failed / out_of_domain / unsupported_structure / invalid_input; Flux adds
fmp_unavailable).  No OA, no disk writes.
"""
import copy
import math
import os
from pathlib import Path
import re
import shutil
import sys

import edition_data

QUICK_SCHEMA = 'flux.quick_model.v1'
FMP_SCHEMA = 'fmp.quick_model.v1'
FMP_STATUSES = ('ok', 'fit_gate_failed', 'out_of_domain', 'unsupported_structure', 'invalid_input')
ROLE_ORDER = {'inductor': ['P', 'N', 'CT'], 'transformer': ['P1', 'P2', 'S1', 'S2', 'PCT', 'SCT']}
# Folder names of the model fitter searched beside the Flux folder, its main repository first.  An installation may
# name more (edition_data.json "fitter_folders").
SIBLINGS = tuple(dict.fromkeys(list(edition_data.get('fitter_folders') or ()) + ['fmp']))
BUNDLED = 'fmp'            # the copy that comes with Flux (delivery_tools/bundle_fmp.py)
NETMODEL = Path('modelpack') / 'quick' / 'netmodel.py'
# fmp's coil model always carries Flux's 5 um leg stub (``leg_length = 5``): whatever a design's ``leg_length`` adds
# beyond it is a leg the caller would have to give.  fmp's own constant (BUILTIN_LEG_ATTRS on netmodel or its sibling
# legs module) wins when the package publishes one.
FMP_BUILTIN_LEG_UM = 5.0
BUILTIN_LEG_ATTRS = ('FLUX_LEG_LENGTH_UM', 'BUILTIN_LEG_LENGTH_UM', 'LEG_STUB_UM', 'STUB_UM')
AUTO_LEGS_SOURCE = 'auto_from_design_leg_length'
HERE = Path(__file__).resolve().parent


_VARIABLE = re.compile(r'\$\{(\w+)(?::-([^}$`]*))?\}|\$(\w+)')


def _expand(value, name):
    """``${VAR:-default}``, ``${VAR}`` and ``$VAR`` (from the environment; ``~`` and ``$HOME`` too); any other use of
    ``$`` or a backquote (command substitution, ``${VAR:?}``, ...) cannot be read here and is an error."""
    def one(match):
        variable = match.group(1) or match.group(3)
        found = os.environ.get(variable)
        if variable == 'HOME' and not found:
            found = os.path.expanduser('~')
        if found:
            return found
        return match.group(2) or ''
    result = _VARIABLE.sub(one, value)
    if '$' in _VARIABLE.sub('', value) or '`' in value:
        raise ValueError('flux_config.sh: %s=%s uses a form Flux cannot read; write a plain path, ${VAR}, $VAR or '
                         '${VAR:-default}.' % (name, value))
    return os.path.expanduser(result) if result.startswith('~') else result


def _config_value(name, config=None):
    """``export NAME=value`` from flux_config.sh next to Flux (a relative value is relative to the Flux folder)."""
    path = Path(config) if config is not None else HERE / 'flux_config.sh'
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return None
    value = None
    for line in text.splitlines():
        match = re.match(r'\s*(?:export\s+)?%s=(.*)$' % re.escape(name), line)
        if match:
            raw = match.group(1).strip()
            quoted = re.match(r'(["\'])(.*?)\1', raw)
            value = quoted.group(2) if quoted else re.sub(r'\s+#.*$', '', raw).strip()
    if value is None:
        return None                # no such line: not given
    if not value:
        return ''                  # `NAME=` / `NAME=""`: given, and empty -- named but invalid
    value = _expand(value, name)
    if not value:
        return ''                  # given, but empty once expanded: named and invalid, not "not given"
    candidate = Path(value)
    return candidate if candidate.is_absolute() else (path.parent / candidate)


MAIN_REPO = SIBLINGS[0]
MAIN_BRANCHES = ('refs/heads/master', 'refs/heads/main')     # the whole ref: feature/main is not main


def _git_origin(path):
    """(origin url, HEAD ref such as refs/heads/master) of a git clone read from its .git/config and HEAD (no subprocess); '' when
    unknown."""
    git = Path(path) / '.git'
    try:
        text = (git / 'config').read_text(encoding='utf-8', errors='replace')
        head = (git / 'HEAD').read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return '', ''
    match = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', text)
    return (match.group(1) if match else ''), (head[4:].strip() if head.startswith('ref:') else '')


def _is_main_clone(path):
    """A git clone of the fitter's main repository: the last part of its origin url (path or scp style) is
    MAIN_REPO (branch names say nothing)."""
    origin = _git_origin(path)[0].rstrip('/')
    last = re.split(r'[/:\\]', origin)[-1] if origin else ''
    return (last[:-4] if last.endswith('.git') else last) == MAIN_REPO


def _iter_candidates(config=None):
    """The candidates one at a time, in search order (see fmp_candidates); a later source is only read when the
    earlier ones did not decide, so an error in a low-priority source cannot hide a valid explicit root.  An
    explicit source whose value is empty yields ``(how, None)``: named, but invalid."""
    for variable in ('FLUX_FMP_ROOT', 'FMP_ROOT'):    # FMP_ROOT: the former variable (passive_tune and outer optimizers set it)
        if variable in os.environ:                    # set at all counts: an empty value is named-but-invalid
            yield variable, (Path(os.environ[variable]) if os.environ[variable] else None)
    configured = _config_value('FLUX_FMP_ROOT', config)
    if configured is not None:
        yield 'flux_config.sh', (configured or None)
    yield 'bundled', HERE / BUNDLED
    yield 'sibling:%s' % MAIN_REPO, HERE.parent / MAIN_REPO
    try:
        others = sorted(d for d in HERE.parent.iterdir() if d.is_dir() and d != HERE and d.name != MAIN_REPO
                        and (d / '.git').exists())
    except OSError:
        others = []
    clones = [d for d in others if _is_main_clone(d)]
    # a clone on master / main first (the old branch clones after it), then by name
    clones.sort(key=lambda d: (_git_origin(d)[1] not in MAIN_BRANCHES, d.name))
    for d in clones:
        yield 'sibling:clone of %s (%s)' % (MAIN_REPO, d.name), d
    for name in SIBLINGS:
        if name != MAIN_REPO:
            yield 'sibling', HERE.parent / name
    launcher = shutil.which('fmp-app')            # last: an fmp-app launcher on PATH names its checkout (scripts/..)
    if launcher:
        yield 'PATH:fmp-app', Path(os.path.realpath(launcher)).parent.parent


EXPLICIT_SOURCES = ('FLUX_FMP_ROOT', 'FMP_ROOT', 'flux_config.sh')


def fmp_candidates(config=None):
    """[(how, path)] in search order, for quick_model and passive_tune alike: $FLUX_FMP_ROOT, $FMP_ROOT,
    FLUX_FMP_ROOT in flux_config.sh, then the copy inside Flux ('bundled'), then the sibling folders of the Flux folder with the fitter's main
    repository first -- ``../<MAIN_REPO>`` ('sibling:<MAIN_REPO>'), then any git clone there whose origin url
    names it (master / main checkouts first; the branch name is never looked at) ('sibling:clone of <MAIN_REPO>'),
    then the other names of SIBLINGS ('sibling') -- then the checkout of an ``fmp-app``
    found on PATH (no built-in host path).  Reads every source (fmp_root reads them lazily)."""
    return list(_iter_candidates(config))


def fmp_root(config=None):
    """The first candidate with modelpack/quick/netmodel.py: (path, how); (None, None) when none has it.  An
    explicitly named folder (FLUX_FMP_ROOT / FMP_ROOT / flux_config.sh) without netmodel, or named but empty, ends the
    search (no silent fallback to another checkout); sources after the deciding one are not read."""
    for how, path in _iter_candidates(config):
        if path is not None and (path / NETMODEL).is_file():
            return path.resolve(), how
        if how in EXPLICIT_SOURCES:
            return None, how
    return None, None


def _safe_candidates():
    try:
        return fmp_candidates()
    except ValueError as exc:
        return [('flux_config.sh', exc)]


class FmpUnavailable(Exception):
    pass


def _import_netmodel():
    try:
        root, how = fmp_root()
    except ValueError as exc:
        raise FmpUnavailable(str(exc))
    if root is None:
        raise FmpUnavailable('model fitter with modelpack/quick/netmodel.py not found (%s); set FLUX_FMP_ROOT to a '
                             'checkout that has it' % (
                                 'the folder named by %s has none' % how if how else 'searched: ' + ', '.join(
                                     '%s %s' % item for item in _safe_candidates())))
    try:
        netmodel, api = _load(root)
    except Exception as exc:              # noqa: BLE001 - numpy missing, a broken checkout, ...
        raise FmpUnavailable('importing modelpack.quick.netmodel from %s failed: %s: %s'
                             % (root, type(exc).__name__, exc))
    return netmodel, api, root, how


def _load(root):
    """modelpack.quick.{netmodel, api} of exactly this checkout, always under a private package name per path
    (``flux_fmp_<sha12 of the path>``; fmp imports relatively).  The public import state is never touched: no
    sys.path entry, no sys.modules['modelpack'] -- passive_tune._fmp() keeps importing the checkout FMP_ROOT names,
    whatever quick_model loaded before or after."""
    import hashlib
    import importlib
    import importlib.util
    package = Path(root).resolve() / 'modelpack'
    alias = 'flux_fmp_' + hashlib.sha256(str(package.parent).encode()).hexdigest()[:12]
    if alias not in sys.modules:
        spec = importlib.util.spec_from_file_location(alias, str(package / '__init__.py'),
                                                      submodule_search_locations=[str(package)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[alias] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            del sys.modules[alias]
            raise
    try:
        netmodel = importlib.import_module(alias + '.quick.netmodel')
        api = importlib.import_module(alias + '.quick.api')
    except Exception:
        for name in [n for n in sys.modules if n == alias or n.startswith(alias + '.')]:
            del sys.modules[name]
        raise
    return netmodel, api


def _sense(structure, params):
    import passive_registry as reg
    layout = reg.layout_of(structure, params) if structure in reg.STRUCTURE_DATA else None
    return -1 if (layout or {}).get('sense') == 'opposite' else 1


class LegError(ValueError):
    pass


def fmp_builtin_leg_um(netmodel=None):
    """The leg length fmp's coil model already contains: its published constant, else FMP_BUILTIN_LEG_UM."""
    if netmodel is not None:
        package = (getattr(netmodel, '__package__', None) or '')
        for module in (netmodel, sys.modules.get(package + '.legs')):
            for attr in BUILTIN_LEG_ATTRS:
                value = getattr(module, attr, None)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
                        and value >= 0:
                    return float(value)
    return FMP_BUILTIN_LEG_UM


def auto_legs(design_leg_length, builtin):
    """{'length_um': leg_length - builtin} when the design's leg is longer than fmp's built-in stub, else None."""
    try:
        value = float(design_leg_length)
    except (TypeError, ValueError):
        return None
    if isinstance(design_leg_length, bool) or not math.isfinite(value):
        return None
    # the digest reads numbers rounded to 1e-9: a leg_length equal to the built-in one there has no extra leg
    extra = round(round(value, 9) - builtin, 9)
    return {'length_um': extra} if extra > 0 else None


def _lengths(legs, ports):
    """{std port: length um} from {'length_um': L} (every main leg), {std: {'length_um': L}} (per leg, a top-level
    length_um as the default for the others); every main leg needs one, finite and >= 0."""
    if not isinstance(legs, dict):
        raise LegError('legs must be an object: {"length_um": L} or {port: {"length_um": L}}')
    default = legs.get('length_um', legs.get('length'))
    unknown = sorted(k for k in legs if k not in ('length_um', 'length') and k not in ports)
    if unknown:
        raise LegError('legs: unknown ports %s (main ports: %s)' % (', '.join(unknown), ', '.join(ports)))
    out = {}
    for std in ports:
        spec = legs.get(std)
        value = spec.get('length_um', spec.get('length')) if isinstance(spec, dict) else (
            spec if spec is not None else default)
        if value is None:
            raise LegError('legs: no length for %s (give length_um for every main leg or a top-level length_um)'
                           % std)
        import flux_form
        value = flux_form.normalize_value(value, 'float')      # "50" == 50, as the digest reads numbers
        if isinstance(value, bool) or not isinstance(value, float) or not math.isfinite(value) or value < 0:
            raise LegError('legs: length of %s must be a finite number >= 0 um, not %r' % (std, value))
        out[std] = float(value)
    return out


def _model_parameters(params, structure, technology, normalized, layers):
    """``params`` with the PGS / ring size as numbers: the fitter reads both and knows no blank one.  Drawn on the
    technology, else from the size model of the registry; unknown structure: as they are."""
    import flux_api
    import geometry
    import passive_registry as reg
    blank = [name for name in geometry.AUTO_EXTENT_MARGIN
             if params.get(name) is None and geometry.shielding_parameter_active(name, params)]
    if not blank:
        return params
    sizes = {}
    if technology is not None:
        built = flux_api.generate(dict(normalized, layers=layers), technology, include_geometry=False)
        sizes = (built.get('shield_extents') or {}) if built.get('ok') else {}
    if structure in reg.STRUCTURE_DATA and any(sizes.get(name) is None for name in blank):
        sizes = geometry.shield_extents(normalized['parameters'], extent=reg.extent_estimate(structure, params))
    return dict(params, **{name: sizes[name] for name in blank if sizes.get(name) is not None})


def _drawn(design, technology):
    """(pins by name, custom pin -> leg) of a design that must generate on the technology, else LegError."""
    import flux_api
    built = flux_api.generate(design, technology, include_geometry=False)
    if not built.get('ok'):
        raise LegError('the design does not generate on this technology: %s' % ', '.join(
            sorted({str(e.get('code')) for e in built.get('errors') or []})), built.get('errors') or [])
    pins = {p['name']: p for p in built.get('pins') or []}
    custom = {item['name']: item['leg'] for item in ((built.get('metrics') or {}).get('leg_pins') or {}).get('pins')
              or [] if isinstance(item, dict) and item.get('name') and item.get('leg')}
    return pins, custom


def _legs(structure, cls, design, legs, technology, drawn=None, netmodel=None):
    """fmp leg spec (as api.evaluate) from the caller's lengths and the drawn pins; Flux's legs_used record.

    With a technology the design must generate and draw every main pin (else LegError with the generator's
    errors): no silent fallback to estimated pins.  Without one the widths / pitch come from the parameters
    (``estimated: true``)."""
    import flux_api
    import passive_registry as reg
    auto = None
    if legs is None:
        # the design's own leg beyond fmp's built-in stub is added automatically
        builtin = fmp_builtin_leg_um(netmodel)
        raw = flux_api.normalize(design)['parameters'].get('leg_length')
        legs = auto = auto_legs(raw, builtin)
        if auto is None:
            return None, None
    table = reg.port_table(structure)
    main = list(reg.CLASSES[cls]['required'])
    lengths = _lengths(legs, main)
    pins = None
    if technology is not None:
        pins, custom = drawn if drawn is not None else _drawn(design, technology)
        # a main leg whose pin custom leg pins renamed (leg_pins): its first pin on that leg stands for it
        for name, leg in custom.items():
            pins.setdefault(leg, pins.get(name))
        missing = [std for std in main if not pins.get(table[std]['pin'])]
        if missing:
            raise LegError('generated design has no pin for %s' % ', '.join(missing))
    p = flux_api.normalize(design)['parameters']
    defaults = flux_api._models()[structure]['defaults']

    def facts(a, b, width_key, gap_key='terminal_gap'):
        if pins is not None:
            pa, pb = pins[table[a]['pin']], pins[table[b]['pin']]
            (x0, y0), (x1, y1) = pa['bbox']
            across = 0 if pa.get('access_direction') in ('bottom', 'top') else 1
            width = (x1 - x0) if across == 0 else (y1 - y0)
            # centre pitch across the legs (a custom pin may sit higher on its leg)
            pitch = abs(pa['center'][across] - pb['center'][across]) if pa.get('access_direction') == \
                pb.get('access_direction') else math.hypot(pa['center'][0] - pb['center'][0],
                                                           pa['center'][1] - pb['center'][1])
            return dict(width_um=round(width, 6), pitch_um=round(pitch, 6), layer=pa['layer'])
        width = float(p.get(width_key, defaults.get(width_key)) or 0)
        gap = p.get(gap_key)
        if gap is None:                       # a winding without its own gap uses the shared one
            gap = p.get('terminal_gap', defaults.get('terminal_gap'))
        gap = float(gap or 0)
        return dict(width_um=width, pitch_um=round(gap + width, 6), layer=(design.get('layers') or {}).get('body'),
                    estimated=True)

    def entry(f, la, lb):
        out = dict(length=[la, lb] if la != lb else la, width=f['width_um'], pitch=f['pitch_um'])
        if f.get('layer'):
            out['layer'] = f['layer']
        return out
    used = {}
    if cls == 'inductor':
        f = facts('P', 'N', 'width')
        used = {'P': dict(f, length_um=lengths['P']), 'N': dict(f, length_um=lengths['N'])}
        return entry(f, lengths['P'], lengths['N']), _source(used, auto, builtin if auto else None, raw if auto else None)
    spec = {}
    for winding, (a, b, key, gap_key) in (('P', ('P1', 'P2', 'primary_width', 'primary_terminal_gap')),
                                          ('S', ('S1', 'S2', 'secondary_width', 'secondary_terminal_gap'))):
        f = facts(a, b, key, gap_key)
        spec[winding] = entry(f, lengths[a], lengths[b])
        used[a], used[b] = dict(f, length_um=lengths[a]), dict(f, length_um=lengths[b])
    return spec, _source(used, auto, builtin if auto else None, raw if auto else None)


def _source(used, auto, builtin, design_leg_length):
    """Mark the legs_used entries that came from the design's leg_length (nothing for caller-given legs)."""
    if auto:
        for entry in used.values():
            entry.update(source=AUTO_LEGS_SOURCE, design_leg_length=float(design_leg_length), fmp_builtin=builtin)
    return used


def _fmp_sheet_resistance(netmodel):
    """{fmp metal name: sheet resistance ohm/sq} of the metals fmp's leg model knows (its own table; the leg spec can
    only name one of them), {} when it cannot be read."""
    try:
        table = netmodel.api.LG.METAL
        return {name: 1.0 / (m['t'] * 1e-6 * m['sigma']) for name, m in table.items()}
    except Exception:                     # noqa: BLE001 - a stand-in or another fmp layout
        return {}


def _pdk_sheet_resistance(technology):
    import flux_api
    try:
        entry = flux_api._technology_entry(technology)
    except Exception:                     # noqa: BLE001
        return {}
    out = {}
    for layer in (entry or {}).get('layers') or []:
        value = layer.get('sheet_resistance') if isinstance(layer, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        try:
            number = float(value)                       # an int beyond float range overflows: as if none given
        except OverflowError:
            continue
        if math.isfinite(number) and number > 0:        # inf / nan / <= 0: as if the PDK gave none
            out[layer.get('name')] = number
    return out


def _auto_fallbacks(spec, used, netmodel=None, technology=None):
    """[(note, spec, legs_used, detail)] to retry with when fmp refuses the automatic legs.

    fmp's leg model takes a metal only by the name of its own table (the spec has no sheet resistance / thickness).
    Leg by leg: a metal fmp knows stays as drawn; a PDK metal it does not know is mapped to the fmp metal of nearest
    sheet resistance (ratio) when the PDK gives a finite positive one, else that leg alone is sent without a metal name
    (fmp's default).  When fmp's table cannot be read the legs are tried one winding after the other.  Last: no legs.
    Every note names the drawn metal, the metal modelled and both sheet resistances.  (A mapped metal may change the
    fit-gate result against the unmapped default: the sheet resistance it models is the PDK's, not M9's.)"""
    fmp_rs = _fmp_sheet_resistance(netmodel) if netmodel is not None else {}
    pdk_rs = _pdk_sheet_resistance(technology) if technology is not None else {}
    windings = [(None, spec)] if 'length' in spec else list(spec.items())
    with_layer = [key for key, item in windings if item.get('layer')]
    rejected = [key for key in with_layer if not fmp_rs or dict(windings)[key]['layer'] not in fmp_rs]

    def attempt(choices):
        """choices {winding key: target metal or None (no name)}; the other windings stay as drawn."""
        detail, new_spec = {}, {}
        for key, item in windings:
            new = dict(item)
            if key in choices:
                layer = item['layer']
                new.pop('layer')
                if choices[key]:
                    new['layer'] = choices[key]
                detail[layer if key is None else key + ':' + layer] = dict(
                    winding=key, drawn=layer, drawn_ohm_per_sq=pdk_rs.get(layer), modelled=choices[key] or 'fmp default',
                    modelled_ohm_per_sq=fmp_rs.get(choices[key] or 'M9'))
            new_spec[key] = new
        modelled = {key: (new_spec[key].get('layer') or 'fmp default') for key in choices}
        new_used = {}
        for pin, entry in used.items():
            key = None if None in new_spec else pin[:1]
            changed = dict(entry)
            if key in choices:
                changed['fmp_layer'] = modelled[key]
            new_used[pin] = changed
        return (new_spec[None] if None in new_spec else new_spec), new_used, detail

    def describe(detail):
        return '; '.join('%s%s (%s ohm/sq) modelled as %s (%s ohm/sq)' % (
            '' if d['winding'] is None else d['winding'] + ' leg ', d['drawn'], d['drawn_ohm_per_sq'], d['modelled'],
            d['modelled_ohm_per_sq'] and round(d['modelled_ohm_per_sq'], 5)) for d in detail.values())
    out = []
    if rejected:
        if fmp_rs:
            import math as _m
            choices = {key: (min(fmp_rs, key=lambda n, r=pdk_rs.get(dict(windings)[key]['layer']): abs(_m.log(fmp_rs[n] / r)))
                             if pdk_rs.get(dict(windings)[key]['layer']) else None) for key in rejected}
            trials = [choices]
            if any(choices.values()):
                trials.append({key: None for key in rejected})
        else:
            # fmp's table is unknown: one leg at a time (the feedback tells which leg was the problem), then all
            trials = [{key: None} for key in rejected] if len(rejected) > 1 else []
            trials.append({key: None for key in rejected})
        for choices in trials:
            new_spec, new_used, detail = attempt(choices)
            out.append(('fmp does not know the leg metal; ' + describe(detail), new_spec, new_used, detail))
    out.append(('fmp refused the automatic legs; the model was made without them', None, None, {}))
    return out


_SUBCKT = re.compile(r'^\s*subckt\s+(\S+)\s*\(([^)]*)\)', re.M)


def check_network(network, cls, taps):
    """Problems of an fmp network's ports: terminals must be the standard-role order of the
    design's ports with SUB last, and the Spectre subckt must declare exactly those ports in that order.  Nothing is
    reordered: a mismatch rejects the response."""
    problems = []
    roles = [r for r in ROLE_ORDER[cls] if r in taps or r not in ('CT', 'PCT', 'SCT')]
    expected = roles + ['SUB']
    terminals = list(network.get('terminals') or [])
    if terminals != expected:
        problems.append('terminals %s, expected %s' % (terminals, expected))
    text = network.get('spectre')
    if text:
        found = _SUBCKT.search(text)
        if not found:
            problems.append('no subckt declaration in the Spectre text')
        else:
            declared = found.group(2).split()
            # fmp names the subckt's formal nodes n_<terminal> (SUB as is); the positional order is what counts
            stripped = [d[2:] if d.startswith('n_') else d for d in declared]
            if stripped != terminals:
                problems.append('subckt %s declares (%s), terminals are (%s)' % (
                    found.group(1), ' '.join(declared), ' '.join(terminals)))
            if network.get('subckt_name') and found.group(1) != network['subckt_name']:
                problems.append('subckt name %s, network says %s' % (found.group(1), network['subckt_name']))
    return problems


# Names one process goes by (compared lower case, letters and digits only).  The pack declares its process
# (``process`` of its manifest); a requested technology is the same process only when its name is listed here with
# it (or is the very same name): a low-power or other variant is a different process.  The table is installation data
# (edition_data.json "technology_aliases"); without it only equal normalized names are the same process.
TECHNOLOGY_ALIASES = {key: tuple(names) for key, names in (edition_data.get('technology_aliases') or {}).items()}


def _tech_key(name):
    """Identity of a technology name: its alias-table entry, else the plain normalized name."""
    text = re.sub(r'[^a-z0-9]', '', str(name or '').lower())
    for key, names in TECHNOLOGY_ALIASES.items():
        if text in names:
            return key
    return text


def _calibrated_technology(result):
    """The process the model pack was calibrated for (fmp's own field, else its pack manifest's ``process``); None
    when it cannot be read."""
    for key in ('calibrated_technology', 'process'):
        if isinstance(result.get(key), str) and result[key]:
            return result[key]
    path = (result.get('pack') or {}).get('path')
    if path:
        try:
            import json
            process = json.loads((Path(path) / 'manifest.json').read_text()).get('process')
            if isinstance(process, str) and process:
                return process
        except (OSError, ValueError, AttributeError):
            pass
    return None


def _requested_technology(technology):
    """Name of the technology the caller asked for (None: none given or unnamed)."""
    if technology is None:
        return None
    import flux_api
    try:
        entry = flux_api._technology_entry(technology) or {}
    except Exception:                     # noqa: BLE001
        return None
    tech = entry.get('_tech') if isinstance(entry.get('_tech'), dict) else {}
    name = entry.get('technology') or tech.get('technology') or entry.get('name')
    return name if isinstance(name, str) and name else None


def quick_model(design, technology=None, f_hz=None, f0_hz=None, legs=None, elements=True, name=None, gate=None,
                pack=None):
    import flux_api
    import flux_version
    import passive_registry as reg
    ident = flux_version.identity(flux_api.ROOT, flux_api.VERSION_FILE)
    out = dict(schema=QUICK_SCHEMA, status='ok', structure=None, reasons=[], errors=[], warnings=[],
               flux={k: ident.get(k) for k in ('commit', 'dirty', 'source')})
    issues, unused = flux_api._input_issues(design)
    if issues:
        out.update(status='invalid_input', errors=issues, reasons=[e['message'] for e in issues])
        return out
    try:
        # the parameters fmp sees are exactly the canonical ones the digest is built from:
        # "8" and 8 give the same digest and the same model
        canonical = flux_api.canonical_design(design)
        out['design_sha256'] = flux_api.design_digest(design)
        normalized = flux_api.normalize(design)
    except ValueError as exc:
        out.update(status='invalid_input', reasons=[str(exc)],
                   errors=[dict(code='invalid_design', message=str(exc))])
        return out
    structure = canonical['model']
    out['structure'] = structure
    out['class'] = reg.structure_class(structure) if structure in reg.STRUCTURE_DATA else None
    params = _model_parameters(copy.deepcopy(canonical['parameters']), structure, technology, normalized,
                               design.get('layers') or {})
    try:
        netmodel, api, root, how = _import_netmodel()
    except FmpUnavailable as exc:
        out['parameters'] = params      # what the caller can still use without a fitter
        out.update(status='fmp_unavailable', reasons=[str(exc)], errors=[dict(code='fmp_unavailable',
                                                                              message=str(exc))])
        return out
    sense = _sense(structure, params) if out['class'] == 'transformer' else None
    layers = dict(canonical['layers']) or None
    try:
        drawn_design = dict(normalized, layers=design.get('layers') or {})
        # with a technology the design must generate, legs or not
        drawn = _drawn(drawn_design, technology) if technology is not None else None
        spec, used = _legs(structure, out['class'], drawn_design, legs, technology,
                           drawn, netmodel) if out['class'] else (None, None)
    except LegError as exc:
        out.update(status='invalid_input', reasons=[str(exc.args[0])],
                   errors=list(exc.args[1]) if len(exc.args) > 1 else [dict(code='invalid_legs', message=str(exc.args[0]))])
        return out
    out['fmp'] = dict(path=str(root), found_by=how)
    try:
        result = netmodel.model(structure, params, f_hz=f_hz, legs=spec, f0=f0_hz, sense=sense, pack=pack,
                                layers=layers, name=name, gate=gate)
        if used and any(e.get('source') == AUTO_LEGS_SOURCE for e in used.values()) and \
                isinstance(result, dict) and result.get('status') == 'invalid_input':
            # automatic legs must not make a design unmodellable that models without them: first without the leg
            # metal (fmp may not know the PDK's name), then without the legs
            for note, trial, trial_used, detail in _auto_fallbacks(spec, used, netmodel, technology):
                again = netmodel.model(structure, params, f_hz=f_hz, legs=trial, f0=f0_hz, sense=sense, pack=pack,
                                       layers=layers, name=name, gate=gate)
                if isinstance(again, dict) and again.get('status') != 'invalid_input':
                    result, spec, used = again, trial, trial_used
                    out['warnings'].append(dict(part='legs', code='auto_legs_relaxed', fields=['legs'], message=note,
                                                detail=detail))
                    break
    except getattr(api, 'PackError', ()) as exc:
        out.update(status='fmp_unavailable', reasons=['quick-model pack unusable: %s' % exc],
                   errors=[dict(code='fmp_pack_unavailable', message=str(exc))])
        return out
    except Exception as exc:              # noqa: BLE001 - the wrapper never raises
        out.update(status='invalid_input', reasons=['fmp: %s: %s' % (type(exc).__name__, exc)],
                   errors=[dict(code='fmp_failed', message='%s: %s' % (type(exc).__name__, exc))])
        return out
    if not isinstance(result, dict) or result.get('schema') != FMP_SCHEMA:
        found = result.get('schema') if isinstance(result, dict) else type(result).__name__
        out.update(status='fmp_unavailable', reasons=['unrecognized fmp response schema %r (expected %s)'
                                                      % (found, FMP_SCHEMA)],
                   errors=[dict(code='fmp_schema', message='fmp returned %r' % (found,))])
        return out
    if result.get('status') not in FMP_STATUSES:
        out.update(status='fmp_unavailable', reasons=['unknown fmp status %r' % result.get('status')],
                   errors=[dict(code='fmp_status', message='unknown fmp status %r' % result.get('status'))])
        return out
    def refuse(problem, code='fmp_response'):
        out.update(status='fmp_unavailable', reasons=['fmp response refused: ' + problem],
                   errors=[dict(code=code, message=problem)])
        return out
    if result.get('class') not in (None, out['class']):
        return refuse('class %r for a %s request' % (result.get('class'), out['class']), 'fmp_class')
    if 'network' in result and result['network'] is not None and not isinstance(result['network'], dict):
        return refuse('network is a %s, not an object' % type(result['network']).__name__, 'fmp_ports')
    if result.get('status') == 'ok':
        network = result.get('network')
        if not network:
            return refuse('status ok without a network', 'fmp_ports')
        if not network.get('spectre') or not _SUBCKT.search(network.get('spectre') or ''):
            return refuse('status ok without a Spectre subckt declaration', 'fmp_ports')
    flux_part = {k: out[k] for k in ('schema', 'flux', 'design_sha256', 'warnings', 'errors')}
    merged = copy.deepcopy(result)
    merged['fmp_schema'] = merged.pop('schema')
    merged.update(flux_part, warnings=list(out['warnings']) + [w for w in result.get('warnings') or [] if isinstance(w, dict)])
    merged['fmp'] = dict(merged.get('fmp') or {}, path=str(root), found_by=how)
    merged['class'] = out['class']
    merged['legs_spec'] = spec
    merged['legs_used'] = used
    network = merged.get('network')
    if network:
        taps = [role for role, key in (('CT', 'center_tap'), ('PCT', 'primary_center_tap'),
                                       ('SCT', 'secondary_center_tap')) if params.get(key) is True]
        problems = check_network(network, out['class'], taps)       # the requested class and ports
        if problems:
            return refuse('network ports inconsistent: ' + '; '.join(problems), 'fmp_ports')
        network.setdefault('prior_elements', [])
    # the pack is calibrated for one process: a model asked for another technology is a proxy, never "ok"
    calibrated, requested = _calibrated_technology(result), _requested_technology(technology)
    merged['calibrated_technology'], merged['requested_technology'] = calibrated, requested
    if calibrated and requested and _tech_key(calibrated) != _tech_key(requested):
        message = ('the quick-model pack is calibrated for %s, the design is for %s: the result is a proxy '
                   '(not calibrated for this technology); leg metals follow auto_legs_relaxed / legs_used[].fmp_layer'
                   % (calibrated, requested))
        merged['warnings'].append(dict(part='technology', code='cross_technology_proxy', fields=['technology'],
                                       message=message, calibrated_technology=calibrated,
                                       requested_technology=requested))
        if merged.get('status') == 'ok':
            merged['status'] = 'proxy'
        merged['reasons'] = list(merged.get('reasons') or []) + [message]
    if network and not elements:
        merged['network'] = network = None
    merged['prior_elements'] = list((network or {}).get('prior_elements') or [])
    merged['uncertainty_p90'] = {k: v for k, v in (merged.get('uncertainty') or {}).items() if k.endswith('_p90')}
    return merged
