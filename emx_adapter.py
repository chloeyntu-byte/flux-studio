"""Portable, explicit EMX handoff for generated RF passives.

The UI/optimizer may call discover_config -> prepare_job -> export_layout ->
run_job from its worker.  No extraction is submitted by discovery/preparation.
Process/material accuracy is separate from a successful native-pin extraction.
Only Python's standard library is required; native environments stay in children.
"""
import contextlib
import copy
import hashlib
import json
from _vendor.vco_shared import edautil
import logging
import math
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import shlex
import stat
import struct
import subprocess
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import em_solver
import emx_process
import jobfiles
import layer_map as layer_map_module
import runtime_config
from _vendor.vco_shared.edautil import nograph_display

LOG = logging.getLogger('flux.emx')

_NAME = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,79}$')
_DIRECTIONS = {'bottom': 'B', 'top': 'T', 'left': 'L', 'right': 'R'}
LOG_DIR = 'logs'          # every console / tool log of one run directory (docs/FLUX_API.md, Run log)
_CONFIG_KEYS = ('EMX_path', 'EMX_program', 'EMX_layer_table', 'EMX_process_path', 'EMX_process_name')


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _hash_job(path):
    """sha256 of a file in a job directory (an output the native tool wrote): opened without following a link."""
    return jobfiles.sha256_file(path)


def _hash(path):
    return edautil.sha256_file(path)


def _file(value, field, base=None, executable=False):
    if not isinstance(value, str) or not value or '\x00' in value:
        raise ValueError('EMX {} must name an existing {}.'.format(field, 'executable' if executable else 'file'))
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(base or os.getcwd()) / path
    path = Path(runtime_config.keep_path(path)) if executable else path.resolve()   # keep symlinks of tools
    if not path.is_file() or not os.access(str(path), os.R_OK | (os.X_OK if executable else 0)):
        raise ValueError('EMX {} is unavailable: {}.'.format(field, path))
    return str(path)


def _literal_assignments(path):
    """Read only literal strings/nil/quoted lists; never evaluate SKILL code."""
    from technology import parse_skill
    text = Path(path).read_text(encoding='utf-8')
    if len(text.encode('utf-8')) > 1024 * 1024:
        raise ValueError('EMX configuration exceeds the bounded literal reader limit.')
    result = {}
    for key in _CONFIG_KEYS:
        matches = list(re.finditer(r'(?m)^\s*' + re.escape(key) + r'\s*=\s*', text))
        for match in matches:
            pos = match.end()
            if pos < len(text) and text[pos] == "'":
                pos += 1
            start = pos
            if pos >= len(text):
                continue
            quote, escaped, depth = False, False, 0
            if text[pos] not in ('"', '(') and not text[pos:].startswith('nil'):
                continue
            while pos < len(text):
                char = text[pos]
                if quote:
                    if escaped:
                        escaped = False
                    elif char == '\\':
                        escaped = True
                    elif char == '"':
                        quote = False
                        if depth == 0:
                            pos += 1
                            break
                elif char == '"':
                    quote = True
                elif char == '(':
                    depth += 1
                elif char == ')':
                    depth -= 1
                    if depth == 0:
                        pos += 1
                        break
                elif depth == 0 and char in '\r\n;':
                    break
                elif char == ';':
                    # Comments inside complex expressions are unsupported,
                    # rather than guessed into a possibly different process.
                    break
                pos += 1
            try:
                value = parse_skill(text[start:pos].strip())
            except ValueError:
                continue
            if value is None or isinstance(value, (str, list)):
                result[key] = value
    return result


def _technology_value(value, technology):
    if isinstance(value, list):
        entries = [row[1] for row in value if isinstance(row, list) and len(row) == 2 and row[0] == technology]
        if len(entries) > 1:
            raise ValueError('Ambiguous EMX configuration for attached technology {}.'.format(technology))
        return entries[0] if entries else None
    return value


def _native_tool_hints(runtime):
    """Read only native child tool path hints; never publish the environment."""
    if not runtime.get('env_file') or not runtime.get('user'):
        return {}
    script = 'printf "\\nFLUX_TOOL_HINTS\\0%s\\0%s\\0%s\\0" "${EMX_path-${EMX_PATH-}}" "${EMX_interface_path-${EMX_INTERFACE_PATH-}}" "${PATH-}"'
    command, environment = _native_command(['/bin/bash', '-c', script], runtime, queue=False)
    child = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        try:
            output, _ = child.communicate(timeout=10)
        except subprocess.TimeoutExpired as exc:
            raise ValueError('Native EMX tool-path discovery timed out while reading the configured environment script.') from exc
    finally:
        cleanup = _cleanup_group(child)
        if not cleanup['verified_stopped']:
            raise ValueError('Native EMX tool-path discovery could not stop its owned child process group.')
    marker = b'\nFLUX_TOOL_HINTS\0'
    if child.returncode != 0 or marker not in output or len(output) > 1024 * 1024:
        raise ValueError('Native EMX tool-path discovery failed using the configured environment script.')
    parts = output.rsplit(marker, 1)[1].split(b'\0')
    if len(parts) != 4 or parts[-1]:
        raise ValueError('Native EMX tool-path discovery returned malformed hints.')
    try:
        direct, interface, path = [part.decode('utf-8') for part in parts[:3]]
    except UnicodeDecodeError as exc:
        raise ValueError('Native EMX tool-path hints are not valid UTF-8.') from exc
    return {'emx_path': direct, 'interface': interface, 'path': path}


def _related_emx_configs(virtuoso):
    """Bound discovery to EMX* siblings of the actual Cadence install root."""
    if not virtuoso:
        return []
    roots = [root for root, _ in runtime_config.install_roots(virtuoso)]   # real path and path as given
    if not roots:
        return []
    siblings = []
    for parent in dict.fromkeys(root.parent for root in roots):
        try:
            siblings += sorted(parent.iterdir())
        except OSError:
            continue
    if len(siblings) > 512:
        raise ValueError('Too many sibling products for bounded EMX discovery; set config_file explicitly.')
    result = []
    for sibling in siblings:
        if not sibling.name.upper().startswith('EMX') or not sibling.is_dir():
            continue
        for suffix in ('virtuoso_ui/emxinterface/emxskill/emxconfig.il', 'emxinterface/emxskill/emxconfig.il'):
            candidate = sibling / suffix
            if candidate.is_file():
                result.append(candidate.resolve())
    return result


LICENSE_FAILURE = re.compile(r'licensing error|license call failed|ERROR \(LM[A-Z]-\d+\)|FLEXnet ERROR|cannot find license|'
                             r'no such feature', re.I)
_PROBE_CACHE = {}


class NativeIdentityError(ValueError):
    """No native EMX child process was started: the run identity is not confirmed or not allowed."""


def native_identity_blocker(runtime):
    """Why no native EMX child process may start for this runtime (a phrase), or None.  The one identity rule for
    every EMX subprocess: discovery's tool-path hints and ``--version`` / ``--license`` probes as well as the solve.
    As root, the design user must be known: a non-root design user is switched to with runuser; a root design user
    needs runtime_config.root_native_allowed (TFGEN_ALLOW_ROOT=0 refuses it)."""
    name = (runtime or {}).get('user')
    euid = os.geteuid()
    if not name:
        return 'Flux runs as root and the design user cannot be confirmed' if euid == 0 else None
    try:
        user = pwd.getpwnam(name)
    except KeyError:
        return 'the design user {} does not exist'.format(name)
    if euid not in (0, user.pw_uid):
        return 'Flux runs as uid {} but the design user is {}'.format(euid, name)
    if user.pw_uid == 0:
        allowed, why = runtime_config.root_native_allowed(runtime)
        if not allowed:
            return 'the design user is root and {}'.format(why)
    return None


def _require_native_identity(runtime):
    why = native_identity_blocker(runtime)
    if why:
        raise NativeIdentityError(
            'No EMX process was started: {}. Set TFGEN_RUN_USER to the design user (TFGEN_ALLOW_ROOT=1 for a root '
            'design user), or choose the EMX program explicitly in EMX settings (or TFGEN_EMX) so discovery does '
            'not run it.'.format(why))


def _probe_argv(argv, runtime):
    """argv in the native child environment (env file, helper PATH, runuser) when the runtime names a user, else argv
    as is in Flux's own (non-root) environment.  The run identity is checked first; nothing runs when it fails."""
    _require_native_identity(runtime)
    if runtime and runtime.get('user'):
        return _native_command(argv, runtime, queue=False)
    return list(argv), dict(os.environ)


def probe_emx(executable, runtime=None, timeout=60):
    """A short version / license self-check of one emx: {path, version, licensed, detail}.  ``emx --version`` gives
    the version; ``emx --license`` checks a license out and exits (EMX 5.x / 6.x): a license failure prints
    'licensing error' / 'ERROR (LMF-...)' (and may still exit 0).  TFGEN_EMX_LICENSE_PROBE=0 skips the license part
    and runs nothing (licensed None).  Results are cached per path, size and mtime."""
    path = str(executable)
    try:
        info = os.stat(path)
    except OSError as exc:
        return dict(path=path, version=None, licensed=False, detail='not readable: {}'.format(exc))
    if os.environ.get('TFGEN_EMX_LICENSE_PROBE', '').strip() in ('0', 'no', 'false', 'off'):
        return dict(path=path, version=None, licensed=None, detail='not probed (TFGEN_EMX_LICENSE_PROBE=0)')
    _require_native_identity(runtime)               # before the cache too: a refused identity never gets a result
    key = (path, info.st_size, info.st_mtime, (runtime or {}).get('env_file'), (runtime or {}).get('user'))
    if key in _PROBE_CACHE:
        return dict(_PROBE_CACHE[key])

    def run(flag):
        argv, environment = _probe_argv([path, flag], runtime or {})
        environment = {k: v for k, v in environment.items() if v is not None}
        try:
            done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment,
                                  timeout=timeout, cwd='/')
        except (OSError, subprocess.SubprocessError) as exc:
            return None, str(exc)
        return done.returncode, done.stdout.decode('utf-8', 'replace')
    code, text = run('--version')
    version = None
    match = re.search(r'EMX\s+version\s+([^\s]+)', text or '', re.I)
    if match:
        version = match.group(1)
    code, text = run('--license')
    bad = [line.strip() for line in (text or '').splitlines() if LICENSE_FAILURE.search(line)]
    licensed = code == 0 and not bad
    detail = 'license OK' if licensed else (bad[0] if bad else 'exit code {}: {}'.format(code, (text or '').strip()[-200:]))
    result = dict(path=path, version=version, licensed=licensed, detail=detail)
    _PROBE_CACHE[key] = dict(result)
    return result


def installed_emx_alternatives(executable):
    """Other emx programs of the same installation: ``<root>/bin/emx`` and ``<root>/<emx*>/emx`` where <root> is the
    directory holding the selected program's folder (an EMX product keeps several solver versions side by side)."""
    out = []
    try:
        chosen = Path(executable).resolve()
    except OSError:
        return out
    roots = {chosen.parent.parent}
    if chosen.parent.name == 'bin':
        roots.add(chosen.parent.parent)
    for root in roots:
        try:
            children = sorted(root.iterdir())[:256]
        except OSError:
            continue
        for child in children:
            for candidate in (child / 'emx', child / 'bin' / 'emx'):
                try:
                    if candidate.is_file() and os.access(str(candidate), os.X_OK) and candidate.resolve() != chosen \
                            and str(candidate) not in out:
                        out.append(str(candidate))
                except OSError:
                    continue
    # newest version-looking folder names first (emx64-6.1 before emx64-5.7); bin/ (the product's own) first of all
    def order(item):
        numbers = [int(n) for n in re.findall(r'\d+', Path(item).parent.name)]
        return (Path(item).parent.name != 'bin', [-n for n in numbers])
    return sorted(out, key=order)


def choose_licensed_emx(executable, runtime=None, explicit=False):
    """(executable, probe, warnings): a detected emx when its license self-check passes, otherwise the first other
    installed version that passes; ValueError naming every tried binary when none works.  An explicit choice
    (EMX settings, TFGEN_EMX: possibly a wrapper script) is used as given and not probed."""
    if explicit:
        return executable, dict(path=str(executable), version=None, licensed=None, detail='explicit choice'), []
    probe = probe_emx(executable, runtime)
    if probe['licensed'] is not False:
        return executable, probe, []
    tried = ['{} (version {}): {}'.format(executable, probe['version'] or '?', probe['detail'])]
    working = []
    for other in installed_emx_alternatives(executable):
        alternative = probe_emx(other, runtime)
        if alternative['licensed'] is False:
            tried.append('{} (version {}): {}'.format(other, alternative['version'] or '?', alternative['detail']))
            continue
        working.append((other, alternative))
        if not explicit:
            break
    if working and not explicit:
        other, alternative = working[0]
        return other, alternative, ['EMX {} (version {}) failed its license self-check ({}); using {} (version {}) '
                                    'of the same installation.'.format(executable, probe['version'] or '?',
                                                                       probe['detail'], other, alternative['version'] or '?')]
    if working:
        raise ValueError('The chosen EMX {} failed its license self-check ({}). Licensed versions found: {}. Choose one '
                         'of them in EMX settings.'.format(executable, probe['detail'],
                                                           ', '.join('{} ({})'.format(p, a['version'] or '?') for p, a in working)))
    raise ValueError('No licensed EMX found. Tried: {}. Set CDS_LIC_FILE / LM_LICENSE_FILE (or TFGEN_CADENCE_ENV) for '
                     'the EMX license, or choose another emx in EMX settings.'.format('; '.join(tried)))


def resolve_layer_map(technology, runtime, supplied, env, config_values, config_base, base):
    """The stream layer map of the GDS export (the same for every solver): dict(path, source, candidates, searched).
    Order: explicit field, TFGEN_LAYER_MAP / TFGEN_EMX_LAYER_MAP, EMX_layer_table of the emxconfig (only when it names
    an existing file), automatic detection near the technology library (layer_map.auto_detect).  A named file that
    does not exist is an error; nothing found is an error that lists what was searched."""
    explicit = supplied.get('layer_map')
    if explicit:
        return dict(path=_file(explicit, 'layer map', base), source=layer_map_module.SOURCE_EXPLICIT, candidates=[], searched=[])
    for name in layer_map_module.ENV_NAMES:
        if env.get(name):
            return dict(path=_file(env[name], 'layer map', base), source='environment ' + name, candidates=[], searched=[])
    searched, given = [], []
    table = _technology_value(config_values.get('EMX_layer_table'), technology) if config_values else None
    if isinstance(table, str) and table:
        named = Path(table).expanduser()
        named = named if named.is_absolute() else Path(config_base) / named
        if named.is_file() and os.access(str(named), os.R_OK):
            return dict(path=str(named.resolve()), source=layer_map_module.SOURCE_EMXCONFIG, candidates=[], searched=[])
        searched.append('EMX_layer_table names {} (does not exist)'.format(named))
        given.append('EMX_layer_table names {}, which does not exist.'.format(named))
    else:
        searched.append('EMX_layer_table of emxconfig.il has no entry for {}'.format(technology))
    found = layer_map_module.auto_detect(technology, runtime)
    searched += found['searched'] + ['note: ' + n for n in found['notes']]
    if found['candidates']:
        best = found['candidates'][0]
        LOG.info('Layer map %s auto-detected for %s; candidates: %s', best['path'], technology,
                 ', '.join('{} ({} rows)'.format(c['path'], c['rows']) for c in found['candidates']))
        return dict(path=best['path'], source=layer_map_module.SOURCE_AUTO, candidates=found['candidates'], searched=searched)
    raise ValueError(layer_map_module.not_found_message(technology, '; '.join(searched[:25]) + ('; ...' if len(searched) > 25 else ''), given))


def layer_map_status(technology, runtime=None, explicit=None, solver='emx', environment=None):
    """What the layer map would be for this technology, for the settings page: dict(path, source, candidates, error).
    Uses the full configuration discovery (so an emxconfig.il table counts); when that cannot finish (e.g. no strmout
    for another solver's run) the explicit / environment / automatic sources are tried on their own.  Never raises."""
    runtime = runtime or {}
    overrides = dict(solver=solver)
    if explicit:
        overrides['layer_map'] = explicit
    try:
        found = discover_config(technology, runtime, overrides, environment)
        return dict(path=found['layer_map'], source=found['layer_map_source'], candidates=found['layer_map_candidates'], error=None)
    except Exception as exc:
        first = str(exc)
    env = dict(os.environ if environment is None else environment)
    values = {}
    workspace_config = Path(runtime.get('workspace') or os.getcwd()) / 'emxconfig.il'
    try:
        if workspace_config.is_file():
            values = _literal_assignments(str(workspace_config))
        result = resolve_layer_map(technology, runtime, overrides, env, values, str(workspace_config.parent), runtime.get('workspace') or os.getcwd())
        return dict(path=result['path'], source=result['source'], candidates=result['candidates'], error=None)
    except Exception as exc:
        return dict(path=None, source=None, candidates=[], error=str(exc) if 'layer map' in str(exc).lower() else first)


_DRAWING = threading.local()


@contextlib.contextmanager
def drawing_only():
    """Within this block (this thread) discovery and job preparation serve a GDS stream only: no EMX process file is
    resolved or required, and the prepared job has no solver command."""
    previous = getattr(_DRAWING, 'active', False)
    _DRAWING.active = True
    try:
        yield
    finally:
        _DRAWING.active = previous


# The overrides that say which files and tools to use (the rest are settings of the solve).
TOOL_CHOICE = ('config_file', 'strmout_executable', 'layer_map', 'process_file', 'emx_executable', 'allow_global_process',
               'process_qualification')


def tool_choice(overrides):
    """The file and tool choices of EMX ``overrides``, for a stage that only streams: every stage of a run uses the same
    ones.  Within :func:`drawing_only` without the solver's own (process file, executable)."""
    unused = ('process_file', 'emx_executable') if getattr(_DRAWING, 'active', False) else ()
    return {key: overrides[key] for key in TOOL_CHOICE if key not in unused and (overrides or {}).get(key) not in (None, '')}


def _locate_config(technology, runtime, supplied, env):
    """The emxconfig.il in use and its literal values, with what the tool search needs.  No EMX program is started."""
    if not isinstance(technology, str) or not technology:
        raise ValueError('An actual attached technology identity is required for EMX.')
    solver = em_solver.solver_name(supplied.get('solver'))
    base = runtime.get('workspace') or os.getcwd()
    if supplied.get('technology') not in (None, technology):
        raise ValueError('EMX profile technology does not match the actual attached technology.')
    explicit_executable = (supplied.get('emx_executable') or env.get('TFGEN_EMX')) if solver == 'emx' else None
    explicit_config = supplied.get('config_file') or env.get('TFGEN_EMX_CONFIG')
    if explicit_config:
        _file(str(explicit_config), 'configuration', base)
    if explicit_executable and '/' in explicit_executable:
        _file(explicit_executable, 'executable', base, executable=True)
    hints = {}
    if runtime.get('env_file') and (not explicit_executable or '/' not in explicit_executable):
        if not (explicit_executable and native_identity_blocker(runtime)):   # refused: snapshot PATH, run nothing
            hints = _native_tool_hints(runtime)
    native_path = hints.get('path') if 'path' in hints else runtime.get('environment', {}).get('PATH')
    search_path = env.get('PATH', os.defpath) if native_path is None else native_path
    if explicit_executable and '/' not in explicit_executable and not shutil.which(explicit_executable, path=search_path):
        raise ValueError('EMX executable is unavailable: {} (explicit override; PATH searched).'.format(explicit_executable))
    direct = env.get('EMX_path') or env.get('EMX_PATH') or hints.get('emx_path')
    interface = env.get('EMX_interface_path') or env.get('EMX_INTERFACE_PATH') or hints.get('interface')
    path_program = shutil.which('emx', path=search_path)
    config_path = explicit_config
    config_source = 'explicit configuration' if explicit_config else None
    config_alternatives = []
    candidates = []
    if not config_path:
        # One priority order for the UI and the workers: TFGEN_EMX_CONFIG / config_file (above), the workspace's own
        # emxconfig.il, the EMX interface directory, the installation of the selected emx, then adjacent EMX products.
        # Several files are normal (a workspace file overrides the installation's): the first wins and is recorded.
        labelled = [(Path(base) / 'emxconfig.il', 'workspace')]
        if interface:
            labelled.append((Path(interface) / 'emxskill' / 'emxconfig.il', 'EMX interface directory'))
        program_hint = explicit_executable or (str(Path(direct) / 'emx') if direct else path_program)
        if program_hint:
            resolved = Path(program_hint).expanduser()
            if resolved.is_file():
                kept = Path(runtime_config.keep_path(resolved))
                parents = [kept.parent] + ([kept.resolve().parent] if kept.resolve().parent != kept.parent else [])
                for installation in [q for p in parents for q in (p, p.parent)]:
                    labelled.extend(((installation / 'virtuoso_ui' / 'emxinterface' / 'emxskill' / 'emxconfig.il', 'EMX installation'),
                                     (installation / 'emxinterface' / 'emxskill' / 'emxconfig.il', 'EMX installation')))
        candidates = [path for path, _ in labelled]
        found = []
        for path, label in labelled:
            if path.is_file() and str(path.resolve()) not in [f for f, _ in found]:
                found.append((str(path.resolve()), label))
        if not found:
            found = [(str(p), 'adjacent product of the selected Cadence installation')
                     for p in dict.fromkeys(_related_emx_configs(runtime.get('virtuoso')))]
        if found:
            config_path, config_source = found[0][0], found[0][1] + ' (highest priority of {} found)'.format(len(found))
            config_alternatives = [f for f, _ in found[1:]]
            if config_alternatives:
                LOG.info('EMX configuration %s selected (%s); also found, not used: %s', config_path, found[0][1],
                         ', '.join(config_alternatives))
    values = {}
    config_base = base
    if config_path:
        config_path = _file(str(config_path), 'configuration', base)
        values = _literal_assignments(config_path)
        config_base = str(Path(config_path).parent)
    return dict(solver=solver, base=base, values=values, config_path=config_path, config_base=config_base,
                config_source=config_source, config_alternatives=config_alternatives, candidates=candidates,
                explicit_executable=explicit_executable, direct=direct, search_path=search_path)


def _find_process(technology, supplied, env, located):
    """emx_process.find with the choices of this run and the association of the emxconfig.il in use."""
    values, association = located['values'], dict(config=located['config_path'], base=located['config_base'], looked=located['candidates'])
    try:
        folder, name = values.get('EMX_process_path'), values.get('EMX_process_name')
        if located['config_path'] and not supplied.get('allow_global_process') and not (isinstance(folder, list) and isinstance(name, list)):
            association['problem'] = 'no per-technology EMX_process_path / EMX_process_name'
        else:
            association.update(folder=_technology_value(folder, technology), name=_technology_value(name, technology))
    except ValueError as exc:
        association['problem'] = str(exc)
    if any(not isinstance(association.get(key), (str, type(None))) for key in ('folder', 'name')):
        association['problem'] = 'the process entry for {} is not a file name'.format(technology)
    chosen, by = supplied.get('process_file'), 'EMX setting process_file'
    if not chosen and env.get(emx_process.ENVIRONMENT):
        chosen, by = env[emx_process.ENVIRONMENT], 'environment ' + emx_process.ENVIRONMENT
    # The window fills its field with the file it found and passes on how it found it: such a file is no user's choice.
    shown = supplied.get('process_found')
    if not (isinstance(shown, dict) and chosen and chosen == shown.get('path')):
        shown = None
    elif shown.get('source') != 'auto':
        by, shown = shown.get('found_by') or by, None
    return emx_process.find(technology, None if shown else chosen, by, located['base'], association, shown=shown)


def find_process(technology, runtime=None, overrides=None, environment=None):
    """The process file a run would use: dict(record, process_source, searched), as :func:`discover_config` finds it.
    Only files are read: no EMX program is started and no license is taken.  Raises ValueError (emx_process)."""
    supplied, env = dict(overrides or {}), dict(os.environ if environment is None else environment)
    return _find_process(technology, supplied, env, _locate_config(technology, runtime or {}, supplied, env))


def discover_config(technology, runtime=None, overrides=None, environment=None):
    """Resolve existing tools and an exact techlib process/map association.

    Explicit fields: emx_executable, strmout_executable, process_file, layer_map,
    config_file, technology, process_qualification.  A config process scalar is
    accepted only when the caller explicitly sets allow_global_process=True.
    Configuration-relative paths are based on its own directory, not the GUI.
    """
    supplied = dict(overrides or {})
    env = dict(os.environ if environment is None else environment)
    runtime = runtime or {}
    located = _locate_config(technology, runtime, supplied, env)
    solver, base, values, config_path, config_base = (located[k] for k in ('solver', 'base', 'values', 'config_path', 'config_base'))
    config_source, config_alternatives, candidates = (located[k] for k in ('config_source', 'config_alternatives', 'candidates'))
    explicit_executable, direct, search_path = (located[k] for k in ('explicit_executable', 'direct', 'search_path'))
    attempts = []
    executable = None
    if solver != 'emx':
        pass                # no EMX executable is needed (the stream step still uses strmout and the layer map)
    elif explicit_executable:
        attempts.append('explicit executable: ' + str(explicit_executable))
        executable = (shutil.which(explicit_executable, path=search_path) if '/' not in explicit_executable else explicit_executable)
        if not executable:
            raise ValueError('EMX executable is unavailable: {} (explicit override; PATH searched).'.format(explicit_executable))
        executable = _file(executable, 'executable', base, executable=True)
    else:
        program = values.get('EMX_program') or 'emx'
        if not isinstance(program, str) or not program or '\x00' in program:
            raise ValueError('Invalid EMX_program in configuration {}.'.format(config_path))
        installed = values.get('EMX_path') or direct
        if installed:
            installed_path = Path(installed).expanduser()
            if not installed_path.is_absolute():
                installed_path = Path(config_base) / installed_path
            program_path = Path(program).expanduser()
            candidate = program_path if program_path.is_absolute() else installed_path / program_path
            attempts.append('configuration/tool hint: ' + str(candidate))
            # A selected config's explicit path must not silently switch tools.
            if values.get('EMX_path'):
                executable = _file(str(candidate), 'executable (configuration {})'.format(config_path), config_base, executable=True)
            elif candidate.is_file() and os.access(str(candidate), os.R_OK | os.X_OK):
                executable = runtime_config.keep_path(candidate)
        if not executable:
            if '/' in program:
                candidate = Path(program).expanduser()
                if not candidate.is_absolute(): candidate = Path(config_base) / candidate
                attempts.append('configuration program: ' + str(candidate))
                if candidate.is_file() and os.access(str(candidate), os.R_OK | os.X_OK): executable = runtime_config.keep_path(candidate)
            else:
                attempts.append('native PATH program: ' + program)
                executable = shutil.which(program, path=search_path)
        if not executable and program == 'emx':
            import site_detect
            attempts.append('installed EMX beside the Cadence tools')
            folder = os.path.dirname(str(runtime.get('virtuoso') or ''))
            offered = site_detect.installations('emx', dict(env, PATH=os.pathsep.join(filter(None, (folder, search_path)))))
            executable = offered[0][0] if offered else None
        if not executable:
            raise ValueError('EMX executable is unavailable; tried {}. Configuration candidates: {}. Set emx_executable or config_file.'.format('; '.join(attempts), ', '.join(str(p) for p in candidates) or 'none'))
        executable = _file(executable, 'executable', config_base, executable=True)
    if solver == 'emx':
        executable, emx_probe, probe_warnings = choose_licensed_emx(executable, runtime, explicit=bool(explicit_executable))
    else:
        emx_probe, probe_warnings = {}, []
    strmout = supplied.get('strmout_executable') or env.get('TFGEN_STRMOUT')
    if not strmout and runtime.get('virtuoso'):
        # beside the launcher as given, then in the helper directories of its real installation
        for folder in [os.path.dirname(runtime_config.keep_path(runtime['virtuoso']))] + list(
                runtime.get('helper_dirs') or runtime_config.helper_directories(runtime['virtuoso'])):
            if os.path.isfile(os.path.join(folder, 'strmout')):
                strmout = os.path.join(folder, 'strmout')
                break
    if not strmout:
        strmout = shutil.which('strmout', path=search_path)
    strmout = _file(strmout, 'strmout executable', base, executable=True)
    draw_only = getattr(_DRAWING, 'active', False)
    record = None
    if draw_only:
        process, process_source = None, 'not needed (draw only)'
    elif solver != 'emx':
        process, process_source = None, 'not used by {0} (its technology file is a setting of its own)'.format(em_solver.solver_label(solver))
        if supplied.get('process_file'):
            process, process_source = _file(supplied['process_file'], 'process file', base), 'explicit project override'
    else:
        found = _find_process(technology, supplied, env, located)
        record, process_source = found['record'], found['process_source']
        process = record['path']
    layer_info = resolve_layer_map(technology, runtime, supplied, env, values, config_base, base)
    layer_map = layer_info['path']
    qualification = supplied.get('process_qualification', 'unverified process accuracy')
    warnings = ['Process accuracy is not certified by an extraction completing; verify the destination PDK option and material provenance.']
    warnings.extend(probe_warnings)
    if config_alternatives:
        warnings.append('EMX configuration {} was selected; other configurations found and not used: {}.'.format(config_path, ', '.join(config_alternatives)))
    result = dict(supplied)
    run = dict(supplied.get('run') or {})
    mode = run.get('mode', 'local')
    if solver != 'emx':
        result.update(em_solver.profile(solver).tool(supplied, env, search_path, mode != 'local'))
    submission = em_solver.submissions().get(mode)
    if submission is not None:
        result[submission.prefix + '_executable'] = submission.find(run, env, search_path)
    def origin(field, env_name, found='configuration / PATH search'):
        return ('explicit setting' if supplied.get(field) else 'environment ' + env_name if env.get(env_name) else found)
    sources = dict(
        emx_executable=origin('emx_executable', 'TFGEN_EMX', 'emxconfig / PATH search') if solver == 'emx' else None,
        strmout_executable=origin('strmout_executable', 'TFGEN_STRMOUT', 'Virtuoso helper directories / PATH'),
        process_file=process_source, config_file=config_source)
    for name, item in em_solver.profiles().items():
        key = name + '_executable'
        sources[key] = origin(key, item.environment[key], 'PATH search') if solver == name else None
    for item in em_solver.submissions().values():
        key, env_name = item.prefix + '_executable', item.executable_variable
        sources[key] = (('explicit setting' if run.get(key) else 'environment ' + env_name if env_name and env.get(env_name)
                         else 'PATH search') if item is submission else None)
    result['tool_sources'] = sources
    result.update(technology=technology, emx_executable=executable, strmout_executable=strmout,
                  process_file=process, layer_map=layer_map, layer_map_source=layer_info['source'],
                  layer_map_candidates=layer_info['candidates'], layer_map_searched=layer_info['searched'], config_file=config_path,
                  process_source=process_source, process_qualification=qualification, warnings=warnings,
                  config_source=config_source, config_alternatives=config_alternatives, config_sha256=_hash(config_path) if config_path else None,
                  emx_version=emx_probe.get('version'), emx_license=emx_probe.get('detail'), process=record)
    result.pop('process_found', None)
    if draw_only:
        result['draw_only'] = True
    return result


def port_contract(geometry, config=None):
    """Keep all signal/tap pins; grounds are explicitly declared but not driven."""
    config = config or {}
    grouped = {}
    contacts = {}
    order = []
    for port in geometry.get('ports', []):
        name = port.get('name')
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError('EMX terminal names must be safe explicit identifiers.')
        kind = port.get('kind', 'ground' if name in ('GND_PGS', 'GND_RING') else 'signal')
        if kind not in ('signal', 'tap', 'ground'):
            raise ValueError('Unknown EMX terminal kind for {}.'.format(name))
        if not isinstance(port.get('layer'), str) or not port['layer']:
            raise ValueError('EMX terminal {} has no layer identity.'.format(name))
        box = port.get('bbox')
        if (not isinstance(box, list) or len(box) != 2 or any(not isinstance(p, (list, tuple)) or len(p) != 2 for p in box)
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for p in box for v in p)
                or any(box[1][i] <= box[0][i] for i in (0, 1))):
            raise ValueError('EMX terminal {} has an invalid physical rectangle.'.format(name))
        direction = port.get('access_direction')
        if direction not in (None, 'internal') and direction not in _DIRECTIONS:
            raise ValueError('EMX terminal {} has an invalid access direction.'.format(name))
        row = grouped.get(name)
        if row is None:
            row = dict(name=name, kind=kind, winding=port.get('winding'), endpoint=port.get('endpoint'), regions=[])
            grouped[name] = row
            order.append(name)
        elif any(row[key] != value for key, value in (('kind', kind), ('winding', port.get('winding')), ('endpoint', port.get('endpoint')))):
            raise ValueError('Inconsistent repeated EMX terminal {}.'.format(name))
        row['regions'].append(dict(layer=port['layer'], purpose=port.get('purpose', 'drawing'),
                                   bbox=copy.deepcopy(box), access_direction=direction))
        # Explicit contact (leg_pins ``contact``): a bottom landing is a four-direction pin (EMX makes it an
        # internal port the size of the rectangle, centred on it) attached to the conductor's bottom surface
        # (--bottom).  Pins without it keep their former edge-port behaviour.
        contacts.setdefault(name, []).append(port.get('emx_contact'))
    if not grouped:
        raise ValueError('EMX requires actual generated layout pins.')
    for name, values in contacts.items():
        if len(set(values)) > 1:
            raise ValueError('EMX terminal {} mixes pins with different contacts ({}); give them different names.'
                             .format(name, ', '.join(sorted(str(v) for v in set(values)))))
        if values[0] == 'bottom':
            if any(region['access_direction'] != 'internal' for region in grouped[name]['regions']):
                raise ValueError('EMX bottom-contact pin {} must be a four-direction (internal) pin.'.format(name))
            grouped[name]['contact'] = 'bottom'
    grounds = config.get('ground_ports')
    if grounds is None:
        grounds = [name for name in order if grouped[name]['kind'] == 'ground']
    if not isinstance(grounds, (list, tuple)) or len(set(grounds)) != len(grounds) or any(name not in grouped for name in grounds):
        raise ValueError('EMX ground_ports must reference distinct actual pins.')
    signals = config.get('signal_ports')
    expected = [name for name in order if name not in grounds]
    if signals is None:
        signals = expected
    if not isinstance(signals, (list, tuple)) or len(signals) != len(expected) or set(signals) != set(expected):
        raise ValueError('EMX signals must retain every non-ground pin, including TAP; explicitly ground a TAP only when intended.')
    if not signals:
        raise ValueError('EMX requires at least one signal pin.')
    protocol = config.get('ground_protocol', 'fixed_ground_pins')
    if protocol not in ('fixed_ground_pins', 'local_returns'):
        raise ValueError('Unsupported EMX ground protocol.')
    definitions, included = [], []
    for index, name in enumerate(signals):
        solver_name = 'P{:03d}'.format(index)
        label = name
        if protocol == 'local_returns':
            returned = config.get('return_map', {}).get(name)
            if returned not in grounds:
                raise ValueError('Each local-return signal requires an actual ground pin in return_map.')
            label += ':' + returned
        definitions.append(dict(solver_name=solver_name, pin=name, label=label, driven=True))
        included.append(solver_name)
    if protocol == 'fixed_ground_pins':
        for index, name in enumerate(grounds, len(signals)):
            definitions.append(dict(solver_name='P{:03d}'.format(index), pin=name, label=name, driven=False))
    return dict(terminals=[grouped[name] for name in order], signals=list(signals), grounds=list(grounds),
                definitions=definitions, included=included, protocol=protocol,
                reference=('proc stack-bottom reference with selected ground contacts fixed to zero' if grounds else
                           'proc stack-bottom reference; no physical ground contacts selected') if protocol == 'fixed_ground_pins'
                else 'explicit local return contacts; distinct from fixed Ground pins')


def _run_path(value):
    """Do not canonicalize a task-root symlink into an apparently safe path."""
    path = Path(os.path.abspath(str(Path(value).expanduser())))
    if len(path.parents) > 128:
        raise ValueError('EMX run_dir exceeds the bounded directory-depth limit.')
    for candidate in reversed((path,) + tuple(path.parents)):
        if candidate.is_symlink():
            raise ValueError('EMX run_dir must not traverse a symbolic link: {}.'.format(candidate))
    return path


def resolve_settings(config):
    """Resolve one public, replayable settings record without shell execution."""
    config = dict(config or {})
    result = {}
    for field, default in (('edge_um', .5), ('thickness_um', .5), ('via_merge_um', .5)):
        value = config.get(field, default)
        if isinstance(value, bool):
            raise ValueError('EMX {} must be a positive finite number.'.format(field))
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError('EMX {} must be a positive finite number.'.format(field))
        if not math.isfinite(value) or value <= 0:
            raise ValueError('EMX {} must be a positive finite number.'.format(field))
        result[field] = value
    three_d = config.get('three_d', False)
    if not isinstance(three_d, bool):
        raise ValueError('EMX three_d must be true or false.')
    result['three_d'] = three_d
    parallel = config.get('parallel', 2)
    if isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 1:
        raise ValueError('EMX parallel must be a positive integer.')
    result['parallel'] = parallel
    for field, minimum in (('memory_mb', 64), ('timeout_seconds', 0)):
        value = config.get(field)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0 or value < minimum:
                raise ValueError('EMX {} is invalid.'.format(field))
            if field == 'memory_mb' and (not isinstance(value, int)):
                raise ValueError('EMX memory_mb must be an integer.')
        result[field] = value
    # New options_text supersedes both legacy extra_options and the 3D boolean.
    # If no selector is present, the legacy boolean supplies the default.
    modern = 'options_text' in config
    raw = config.get('options_text') if modern else config.get('extra_options', '')
    if not isinstance(raw, str):
        raise ValueError('EMX options must be text.')
    try:
        extra = shlex.split(raw)
    except ValueError as exc:
        raise ValueError('Invalid EMX extra options: {}'.format(exc)) from exc
    managed = ('--port', '--include', '--exclude', '--cadence-pins', '--format', '--s-file', '--y-file',
               '--z-file', '--output', '--parallel', '--max-memory', '--edge-width', '--thickness',
               '--via-separation', '--3d', '--sweep', '--multi-sweep', '--discrete-frequency',
               '--frequency', '--process', '--proc', '--input', '--define', '--definitions-file',
               '--label-depth', '--label-snap-distance', '--device-label-snap-distance',
               '--signal-ground-separator', '--internal', '--bottom', '--mode', '--collapse',
               '--device-cells-file', '--device-pins-internal', '--touchstone', '--psf')
    normalized = []
    selector = None
    index = 0
    while index < len(extra):
        token = extra[index]
        if not token.startswith('-') or token == '--':
            raise ValueError('Unexpected positional EMX argument: {}.'.format(token))
        key = token.split('=', 1)[0]
        # Reject combined short flags: getopt may interpret a later character
        # as a managed option (for example -CxP0 contains -x).
        if not token.startswith('--') and len(token) > 2:
            raise ValueError('Use individual EMX short options: {}.'.format(token))
        if modern and key == '--3d':
            if selector is not None or '=' not in token:
                raise ValueError('Specify exactly one --3d=<selector> option.')
            selector = token.split('=', 1)[1]
            if not re.fullmatch(r'-?(?:\*|[A-Za-z_][A-Za-z0-9_.-]*(?:,[A-Za-z_][A-Za-z0-9_.-]*)*)', selector):
                raise ValueError('Invalid EMX 3D conductor selector.')
            index += 1
            continue
        plain = '--' + key[5:] if key.startswith('--no-') else key
        if (any(plain == item or plain.startswith(item + '-') for item in managed) or
                (not token.startswith('--') and any(token.startswith(short) for short in ('-e', '-t', '-v', '-p', '-i', '-o', '-x', '-I', '-3', '-f', '-s', '-y', '-l', '-b')))):
            raise ValueError('Extra EMX option conflicts with managed inputs/settings: {}.'.format(token))
        if index + 1 < len(extra) and not extra[index + 1].startswith('-'):
            value = extra[index + 1]
            if '=' in token:
                raise ValueError('Unexpected positional EMX argument: {}.'.format(value))
            if token.startswith('--'):
                # Bind the value unambiguously even if this is a boolean/unknown flag.
                normalized.append(token + '=' + value)
            elif token == '-a':
                normalized.extend((token, value))
            else:
                raise ValueError('Use a long --option=value for this option value: {}.'.format(token))
            index += 2
        else:
            normalized.append(token)
            index += 1
    extra = normalized
    # Port numerics: managed, validated, recorded in the solver argv.
    internal = config.get('internal_region_um')
    if internal is not None:
        if isinstance(internal, bool) or not isinstance(internal, (int, float)) or not math.isfinite(internal) or internal <= 0:
            raise ValueError('EMX internal_region_um must be a positive number.')
        internal = float(internal)
    result['internal_region_um'] = internal
    pairs = config.get('mode_pairs') or []
    if not isinstance(pairs, (list, tuple)) or not all(
            isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(n, str) and n for n in p) and p[0] != p[1] for p in pairs):
        raise ValueError('EMX mode_pairs must be a list of [P, N] pin-name pairs.')
    result['mode_pairs'] = [list(p) for p in pairs]
    edges = config.get('edge_width') or {}
    if not isinstance(edges, dict) or not all(
            isinstance(k, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k) and not isinstance(v, bool) and
            isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for k, v in edges.items()):
        raise ValueError('EMX edge_width must map process layer names to positive edge sizes (um).')
    result['edge_width'] = {k: float(v) for k, v in sorted(edges.items())}
    uniform = config.get('uniform_sources')
    if uniform is not None and not isinstance(uniform, bool):
        raise ValueError('EMX uniform_sources must be true, false or omitted.')
    if config.get('equal_current') is True and uniform is None:
        uniform = True          # the shared "Equal current" setting: EMX --uniform-sources (otherwise automatic)
    result['uniform_sources'] = uniform
    result['port_numerics'] = config.get('port_numerics') if isinstance(config.get('port_numerics'), str) else None
    selector = selector if selector is not None else ('*' if three_d else '-*')
    result['three_d_selector'] = selector
    result['three_d'] = selector != '-*'
    if modern:
        result['options_text'] = raw
    result['extra_options'] = raw if not modern else ''
    result['extra_argv'] = extra
    return result


def resolve_run_settings(config):
    """resolve_settings for the selected solver (EMX unchanged; a profile: its own validated settings, same record shape)."""
    solver = em_solver.solver_name((config or {}).get('solver'))
    if solver == 'emx':
        return resolve_settings(config)
    own = em_solver.profile(solver).resolve(config)
    base = {k: v for k, v in dict(config).items() if k not in ('options_text', 'extra_options', solver, 'run', 'solver')}
    base.update(edge_um=own['edge_um'], thickness_um=own['thickness_um'], via_merge_um=own['via_merge_um'], parallel=own['parallel'])
    settings = resolve_settings(base)
    settings.update({'solver': solver, solver: {k: v for k, v in own.items() if k != 'frequencies_hz'},
                     'equal_current': own['equal_current'], 'uniform_sources': own['equal_current']})
    return settings


def prepare_job(source, geometry, config, run_dir):
    """Freeze a job contract; no process launch, directory creation or mutation."""
    if 'shared_conductors' in (config or {}):
        # never from a job config; an assembly declares it (its EM geometry carries the validated list).
        raise ValueError('shared_conductors cannot be set in an EMX config; declare options.shared_ground_conductors '
                         'in the assembly.')
    source = copy.deepcopy(source)
    for key in ('library', 'cell', 'view', 'technology'):
        if not isinstance(source.get(key), str) or not _NAME.fullmatch(source[key]):
            raise ValueError('EMX source requires exact safe library/cell/view/technology identities.')
    if source['technology'] != config.get('technology'):
        raise ValueError('EMX source and process profile refer to different attached technologies.')
    for key in ('workspace', 'cds_lib', 'library_path'):
        if not source.get(key):
            raise ValueError('EMX source is missing {} provenance.'.format(key))
        source[key] = str(Path(source[key]).expanduser().resolve())
    if not Path(source['workspace']).is_dir() or not Path(source['cds_lib']).is_file() or not Path(source['library_path']).is_dir():
        raise ValueError('EMX source workspace/mapping/library is unavailable.')
    source['view_path'] = str(Path(source.get('view_path') or Path(source['library_path']) / source['cell'] / source['view']).resolve())
    try:
        Path(source['view_path']).relative_to(Path(source['library_path']))
    except ValueError:
        raise ValueError('EMX source view must belong to the exact mapped library.')
    oa_files = sorted(Path(source['view_path']).glob('*.oa'))
    if not oa_files or len(oa_files) > 16:
        raise ValueError('EMX requires the existing bounded OA source view, not an uncreated layout.')
    directory = _run_path(run_dir)
    if directory == Path('/') or directory == Path(source['workspace']) or directory.exists():
        raise ValueError('EMX run_dir must be a new private task directory.')
    inputs = {}
    solver = em_solver.solver_name(config.get('solver'))
    run = em_solver.resolve_run(config)
    contract = port_contract(geometry, config)
    if config.get('ground_outputs') and contract['protocol'] == 'fixed_ground_pins':
        # every pin is a port of the result (a campaign: an sNp with as many ports as pins); the grounds stay known as such
        contract['included'] = [row['solver_name'] for row in contract['definitions']]
    required = sorted({(region['layer'], region['purpose']) for terminal in contract['terminals'] for region in terminal['regions']})
    chosen_map, map_candidates = layer_map_module.choose_for_lpps(config, required)
    if chosen_map != config.get('layer_map'):
        config = dict(config, layer_map=chosen_map)
    for key in ('emx_executable', 'strmout_executable', 'process_file', 'layer_map'):
        if solver != 'emx' and key in ('emx_executable', 'process_file') and not config.get(key):
            continue
        if key == 'process_file' and config.get('draw_only'):
            continue
        value = _file(config.get(key), key, executable=key.endswith('executable'))
        inputs[key] = dict(path=value, sha256=_hash(value))
    inputs['cds_lib'] = dict(path=source['cds_lib'], sha256=_hash(source['cds_lib']))
    for index, path in enumerate(oa_files):
        inputs['source_oa_' + str(index)] = dict(path=str(path), sha256=_hash(path))
    mapping = {}
    for line in Path(inputs['layer_map']['path']).read_text(encoding='utf-8').splitlines():
        tokens = shlex.split(line, comments=True)
        if len(tokens) >= 4:
            try:
                value = (int(tokens[2]), int(tokens[3]))
            except ValueError:
                continue
            key = tuple(tokens[:2])
            if key in mapping and mapping[key] != value:
                raise ValueError('Ambiguous native stream map for {}.'.format('/'.join(key)))
            mapping[key] = value
    for terminal in contract['terminals']:
        for region in terminal['regions']:
            key = (region['layer'], region['purpose'])
            if key not in mapping:
                raise ValueError('Native stream map {} ({}) does not contain pin LPP {}.{}'.format(
                    inputs['layer_map']['path'], config.get('layer_map_source') or 'given', '/'.join(key),
                    (' Candidates found by automatic detection: ' + ', '.join(
                        '{} (missing {})'.format(c['path'], ','.join(c['missing'][:3])) for c in map_candidates) + '. Choose the right map in '
                     'EMX settings > Layer map (GDS stream) or TFGEN_LAYER_MAP.') if map_candidates else ''))
            region['gds_layer'], region['gds_datatype'] = mapping[key]
    frequencies = config.get('frequencies_hz', [1e9])
    if solver != 'emx' and 'frequencies_hz' not in config:
        frequencies = em_solver.profile(solver).resolve(config)['frequencies_hz']
    if (not isinstance(frequencies, (list, tuple)) or not 1 <= len(frequencies) <= em_solver.max_points(solver) or
            any(isinstance(f, bool) or not isinstance(f, (int, float)) or not math.isfinite(f) or f < 0 for f in frequencies)
            or all(f == 0 for f in frequencies)):
        # 0 Hz (DC) is allowed as an extra point; at least one frequency must be positive.
        raise ValueError('EMX frequencies_hz must be a bounded nonempty list of non-negative Hz values with at least one positive value.')
    frequencies = sorted(set(float(f) for f in frequencies))
    settings = resolve_run_settings(config)
    settings['frequencies_hz'] = frequencies
    gds = str(directory / 'layout.gds')
    snp = str(directory / ('response.s{}p'.format(touchstone_ports(contract))))
    stream = [inputs['strmout_executable']['path'], '-library', source['library'], '-topCell', source['cell'], '-view', source['view'],
              '-strmFile', gds, '-layerMap', inputs['layer_map']['path'], '-case', 'preserve', '-labelCase', 'preserve',
              '-convertPin', 'geometry', '-convertPcellPin', 'geometry', '-pinAttNum', '1',
              '-logFile', str(directory / LOG_DIR / 'stream.log'), '-summaryFile', str(directory / LOG_DIR / 'stream-summary.txt')]
    if config.get('draw_only'):
        argv = []                       # stream only: there is nothing to solve
    elif solver == 'emx':
        argv = [inputs['emx_executable']['path'], gds, source['cell'], inputs['process_file']['path'], '--cadence-pins=1']
        argv.extend('--port={}={}'.format(row['solver_name'], row['label']) for row in contract['definitions'])
        argv.extend('--include=' + name for name in contract['included'])
        argv.extend('--bottom=' + row['name'] for row in contract['terminals'] if row.get('contact') == 'bottom')
        argv.extend(['--parallel=' + str(settings['parallel']), '-e', format(settings['edge_um'], '.10g'),
                     '-t', format(settings['thickness_um'], '.10g'), '-v', format(settings['via_merge_um'], '.10g')])
        argv.append('--3d=' + settings['three_d_selector'])
        if settings['memory_mb'] is not None:
            argv.append('--max-memory={}M'.format(settings['memory_mb']))
        argv.extend(settings['extra_argv'])
        if settings['internal_region_um'] is not None:
            argv.append('--internal=*,' + format(settings['internal_region_um'], '.10g'))
        solver_of = {row['pin']: row['solver_name'] for row in contract['definitions'] if row.get('driven', True)}
        for p_pin, n_pin in settings['mode_pairs']:
            if p_pin not in solver_of or n_pin not in solver_of:
                raise ValueError('EMX mode pair {} / {} must name driven ports of this job.'.format(p_pin, n_pin))
            argv.append('--mode=+{}-{}'.format(solver_of[p_pin], solver_of[n_pin]))
        for layer, size in settings['edge_width'].items():
            argv.append('--edge-width={},{}'.format(layer, format(size, '.10g')))
        # Internal ports (four-direction pins: tap_lead none, bottom-contact leg pins): the default EMX source lets
        # current jump between the cells of one port region through a zero-impedance return, an extra parasitic
        # path even while that port is open: with the CT open, tap_lead none raised the differential R and lowered Q
        # against the routed lead; with --uniform-sources both match the routed lead.  So it is
        # enabled by default when such a port exists (it acts on every port region of the run).
        # Any internal shape counts, also one region of a terminal that has edge regions too.
        internal_ports = any(region['access_direction'] == 'internal'
                             for terminal in contract['terminals'] for region in terminal['regions'])
        uniform = settings['uniform_sources']
        if uniform is None:
            uniform = internal_ports or '--uniform-sources' in argv
        if uniform and '--uniform-sources' not in argv:
            argv.append('--uniform-sources')
        elif not uniform:
            argv = [token for token in argv if token != '--uniform-sources']
            settings['extra_argv'] = [token for token in settings['extra_argv'] if token != '--uniform-sources']
        settings['uniform_sources'] = uniform
        settings['frequencies_hz'] = frequencies
        argv.extend(['--no-flexnet-queue', '--format=touchstone', '--s-file=' + snp])
        argv.extend(format(f, '.17g') for f in frequencies)
    else:
        profile_line, argv, solver_info = _profile_command(solver, config, inputs, source, contract, gds, directory)
        snp = solver_info['touchstone']
        contract = solver_info['ports']
        settings['frequencies_hz'] = frequencies
    connectivity = None
    if (geometry.get('metrics') or {}).get('assembly'):
        # the streamed GDS of an assembly (Passive_TOP / EM cell) is checked for real-metal connectivity
        # before anything is solved (export_layout).
        import magconn
        connectivity = magconn.gds_spec(geometry, mapping, config.get('conductor_stack'),
                                        (geometry.get('metrics') or {}).get('shared_conductors'),
                                        proc=(inputs.get('process_file') or {}).get('path'))
    command_line = em_solver.shell_line(argv) if solver == 'emx' or config.get('draw_only') else profile_line
    job = dict(schema='tfgen.emx.job.v1', status='prepared', created_utc=_utc(), source=source, connectivity_spec=connectivity,
                run_dir=str(directory), inputs=inputs, geometry_sha256=hashlib.sha256(json.dumps(geometry, sort_keys=True).encode('utf-8')).hexdigest(),
                ports=contract, frequencies_hz=frequencies, stream_argv=stream, emx_argv=argv,
                outputs=dict(gds=gds, touchstone=snp), resources=dict(parallel=settings['parallel'], memory_mb_soft=settings['memory_mb'], edge_um=settings['edge_um'], timeout_seconds=settings['timeout_seconds']), effective_settings=settings,
                config_provenance=dict(path=config.get('config_file'), source=config.get('config_source'), sha256=config.get('config_sha256')),
                process_qualification=config.get('process_qualification', 'unverified process accuracy'),
                warnings=list(config.get('warnings', [])), stages=[])
    if 'process_file' in inputs:
        job['process'] = _process_record(config.get('process'), inputs['process_file'])
    # Run record: which solver, its full command line, how it is executed.
    tool_sources = dict(config.get('tool_sources') or {})
    if solver != 'emx':
        item = em_solver.profile(solver)
        tool_sources[item.tech_input] = '{} setting / {}'.format(solver, item.environment[item.tech_input])
    job.update(solver=solver, command_line=command_line, execution=_execution(run, config), tool_sources=tool_sources,
               layer_map_info=dict(path=inputs['layer_map']['path'], source=config.get('layer_map_source') or 'given',
                                   candidates=map_candidates, searched=list(config.get('layer_map_searched') or [])))
    if solver != 'emx' and not config.get('draw_only'):
        job.pop('emx_argv', None)
        job.update({'solver_argv': argv, solver: solver_info['record']})
        job['warnings'].extend(solver_info['warnings'])
        job['outputs'].update(touchstone=solver_info['touchstone'])
    note = em_solver.parallel_warning(settings.get('parallel'), run)
    if note:
        job['warnings'].append(note)
    return job


def _process_record(found, used):
    """The ``process`` section of the job: how the process file was found, for the file that is used."""
    if not isinstance(found, dict) or found.get('path') != used['path']:
        found = emx_process.record(used['path'], 'user', 'given with the job settings')
    return dict(copy.deepcopy(found), path=used['path'], sha256=used['sha256'])


def _execution(run, config):
    """How the solver command runs: locally, or through a submission program (run.sh in the job directory; the program
    waits until the server job has finished)."""
    if run['mode'] == 'local':
        return dict(mode='local')
    submission = em_solver.submissions()[run['mode']]
    prefix = submission.prefix
    exe = config.get(prefix + '_executable') or submission.program_name
    log = LOG_DIR + '/solver.log'
    return dict(run, **{prefix + '_executable': exe or submission.program(run), prefix + '_argv': submission.argv(run, exe, log=log),
                        prefix + '_command': submission.line(run, exe, log=log), 'script': 'run.sh', 'log': log})


def _profile_command(solver, config, inputs, source, contract, gds, directory):
    profile = em_solver.profile(solver)
    own = profile.resolve(config)
    ports, included = em_solver.solver_ports(contract, own['include_grounds'])
    contract = dict(contract, included=included)
    executable, local_file, note = profile.executable(own, config, em_solver.resolve_run(config)['mode'])
    warnings = [note] if note else []
    if local_file:
        executable = _file(executable, solver + ' executable', executable=True)
        inputs[solver + '_executable'] = dict(path=executable, sha256=_hash(executable))
    if own['tech_file'] and os.path.isfile(own['tech_file']):
        inputs[profile.tech_input] = dict(path=own['tech_file'], sha256=_hash(own['tech_file']))
    if contract['grounds']:
        warnings.append(profile.ground_note(own['include_grounds'], len(included)))
    top = source['cell']
    line, argv = profile.command(own, executable, Path(gds).name, top, top, ports, included, directory)
    snp = str(directory / '{}.s{}p'.format(top, len(included)))
    record = dict(settings={k: v for k, v in own.items() if k != 'frequencies_hz'}, ports=ports, included=included, sparam=top,
                  work_dir=str(directory), corners=own['corners'], temperatures_c=own['temperatures_c'])
    record.update(profile.record_extras(own))
    return line, argv, dict(touchstone=snp, ports=contract, record=record, warnings=warnings)


def _real8(data):
    if len(data) != 8:
        raise ValueError('Malformed GDS real8.')
    if data == b'\0' * 8:
        return 0.0
    return (-1 if data[0] & 0x80 else 1) * (int.from_bytes(data[1:], 'big') / float(1 << 56)) * 16 ** ((data[0] & 0x7f) - 64)


def audit_gds(path, ports, top_cell, max_bytes=256 * 1024 * 1024):
    """Verify actual native property1 pins, rectangles and access directions."""
    file = Path(path)
    if not file.is_file() or file.stat().st_size > max_bytes:
        raise ValueError('EMX GDS is missing or exceeds the bounded audit limit.')
    data = jobfiles.read_file(file, limit=max_bytes)
    offset, cell, current, attribute, scale, ended = 0, None, None, None, None, False
    records, names, pin_rows, shapes, subcell_pins = 0, [], [], 0, 0
    while offset + 4 <= len(data):
        size, kind, datatype = struct.unpack('>HBB', data[offset:offset + 4])
        if size < 4 or size % 2 or offset + size > len(data):
            raise ValueError('Malformed/truncated GDS record.')
        body = data[offset + 4:offset + size]
        offset += size
        records += 1
        if kind == 3:
            if len(body) != 16:
                raise ValueError('Malformed GDS units.')
            scale = _real8(body[8:]) * 1e6
        elif kind == 6:
            cell = body.rstrip(b'\0').decode('ascii')
            names.append(cell)
        elif kind in (8, 9, 10, 11, 12, 45):
            current = dict(kind=kind, cell=cell, properties=[])
        elif kind == 13 and current is not None:
            current['layer'] = struct.unpack('>h', body)[0]
        elif kind in (14, 22) and current is not None:
            current['datatype'] = struct.unpack('>h', body)[0]
        elif kind == 16 and current is not None:
            if len(body) % 8:
                raise ValueError('Malformed GDS coordinates.')
            values = struct.unpack('>' + 'i' * (len(body) // 4), body)
            current['xy'] = [list(values[i:i + 2]) for i in range(0, len(values), 2)]
        elif kind == 43:
            attribute = struct.unpack('>h', body)[0]
        elif kind == 44 and current is not None and attribute == 1:
            parts = body.rstrip(b'\0').decode('ascii', 'replace').split()
            if len(parts) < 4 or any(c not in 'TBLR' for c in parts[0]):
                raise ValueError('Malformed native Cadence pin property1.')
            current['properties'].append(dict(direction=parts[0], name=parts[2]))
        elif kind == 17 and current is not None:
            if current['kind'] in (8, 9, 45):
                shapes += 1
            if current['properties'] and current['cell'] != top_cell:
                # Pins of instantiated cells (an assembly EM cell instancing Passive_TOP) are not EMX labels
                # (label depth 0); only the top cell's pins are the port contract.
                subcell_pins += len(current['properties'])
            elif current['properties']:
                if current['kind'] not in (8, 45) or not current.get('xy'):
                    raise ValueError('Native pin is not a top-level rectangular boundary.')
                for prop in current['properties']:
                    pin_rows.append(dict(current, **prop))
            current = None
        elif kind == 4:
            ended = True
            break
    if not ended or any(data[offset:]) or scale is None or not math.isfinite(scale) or scale <= 0 or top_cell not in names or shapes == 0:
        raise ValueError('GDS has no complete expected structure, units or conductor geometry.')
    expected = {row['name']: row for row in ports['terminals']}
    actual_names = {row['name'] for row in pin_rows}
    if actual_names != set(expected):
        raise ValueError('Native GDS pin names do not match the complete terminal contract; expected {}, found {}.'.format(sorted(expected), sorted(actual_names)))
    matched = []
    for name, terminal in expected.items():
        candidates = [row for row in pin_rows if row['name'] == name]
        if len(candidates) != len(terminal['regions']):
            raise ValueError('Native GDS omitted or duplicated a physical pin region for {}.'.format(name))
        remaining = list(candidates)
        for region in terminal['regions']:
            found = None
            for row in remaining:
                xy = row['xy'][:-1] if row['xy'][0] == row['xy'][-1] else row['xy']
                xs, ys = {p[0] for p in xy}, {p[1] for p in xy}
                if len(xy) != 4 or len(xs) != 2 or len(ys) != 2:
                    continue
                box = [[min(xs) * scale, min(ys) * scale], [max(xs) * scale, max(ys) * scale]]
                desired = _DIRECTIONS.get(region['access_direction'], 'TBLR' if region['access_direction'] == 'internal' else None)
                if (('gds_layer' not in region or (row['layer'] == region['gds_layer'] and row['datatype'] == region['gds_datatype'])) and
                        all(abs(box[i][j] - region['bbox'][i][j]) <= scale * 1.5 + 1e-8 for i in (0, 1) for j in (0, 1)) and
                        (desired is None or row['direction'] == desired)):
                    found = row
                    matched.append(dict(name=name, direction=row['direction'], bbox_um=box, layer=row['layer'], datatype=row['datatype']))
                    break
            if found is None:
                raise ValueError('Native GDS rectangle/access direction differs for {}.'.format(name))
            remaining.remove(found)
    return dict(sha256=_hash_job(file), byte_size=len(data), top_cell=top_cell, records=records,
                geometry_elements=shapes, database_unit_um=scale, native_pins=matched, native_pin_count=len(pin_rows),
                **({'subcell_pins': subcell_pins} if subcell_pins else {}))


def _write(job):
    run_dir = Path(job['run_dir'])
    jobfiles.replace(run_dir, 'job.json', json.dumps(job, indent=2, sort_keys=True) + '\n', 0o644, owner='dir')


# inputs that are records, not frozen files: exempt by name only; every other entry must have
# path and sha256 and still match, else the job stops
INPUT_RECORDS = ('ds_handoff',)


def _check_inputs(job):
    for name, row in job['inputs'].items():
        if name in INPUT_RECORDS:
            continue
        if not isinstance(row, dict) or not isinstance(row.get('path'), str) or not isinstance(row.get('sha256'), str):
            raise ValueError('Frozen EMX input {} has no path / sha256 record.'.format(name))
        if _hash(row['path']) != row['sha256']:
            raise ValueError('Frozen EMX input changed: {}.'.format(name))


def _write_native_input(path, text, runtime):
    """Create a private input readable by the native user, regardless of umask (exclusive, no symlink, relative to
    the opened directory)."""
    user = pwd.getpwnam(runtime['user'])
    path = Path(path)
    if os.geteuid() != 0 and os.geteuid() != user.pw_uid:
        raise ValueError('Native EMX input must belong to the actual design user.')
    fd = jobfiles.create(path.parent, path.name, 0o600, owner=(user.pw_uid, user.pw_gid))
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(text)


def _create_run(job, runtime):
    directory = _run_path(job['run_dir'])
    user = pwd.getpwnam(runtime['user'])
    if os.geteuid() not in (0, user.pw_uid):
        raise ValueError('Native EMX task must belong to the actual design user.')
    if user.pw_uid == 0:
        allowed, why = runtime_config.root_native_allowed(runtime)
        if not allowed:
            raise ValueError('Native EMX task refused: the design user is root and {}.'.format(why))
    if directory.exists():
        raise ValueError('EMX run_dir must be a new private task directory.')
    ancestor = directory.parent
    while not ancestor.exists():
        ancestor = ancestor.parent
    if not ancestor.is_dir():
        raise ValueError('EMX parent is not a directory: {}.'.format(ancestor))
    if not _native_can_access(ancestor, user, os.X_OK):
        blocked = ancestor
        for parent in reversed((ancestor,) + tuple(ancestor.parents)):
            if not _native_can_access(parent, user, os.X_OK):
                blocked = parent
                break
        info = blocked.stat()
        raise ValueError('Native user {} cannot traverse existing EMX parent {} (uid={}, mode={:04o}); '
                         'choose an accessible run root. Existing permissions were unchanged.'.format(
                             user.pw_name, blocked, info.st_uid, stat.S_IMODE(info.st_mode)))
    # Every new component belongs to the design user. Directory descriptors and
    # O_NOFOLLOW prevent a symlink from redirecting privileged mkdir/chown.
    flags = os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0)
    parent_fd = os.open('/', getattr(os, 'O_PATH', os.O_RDONLY) | flags)
    try:
        for index, component in enumerate(directory.parts[1:]):
            try:
                child_fd = os.open(component, getattr(os, 'O_PATH', os.O_RDONLY) | flags, dir_fd=parent_fd)
            except FileNotFoundError:
                os.mkdir(component, mode=0o700, dir_fd=parent_fd)
                child_fd = os.open(component, os.O_RDONLY | flags, dir_fd=parent_fd)
                try:
                    os.fchmod(child_fd, 0o700)
                    if os.geteuid() == 0:
                        os.fchown(child_fd, user.pw_uid, user.pw_gid)
                except Exception:
                    os.close(child_fd)
                    raise
            else:
                if index == len(directory.parts) - 2:
                    os.close(child_fd)
                    raise ValueError('EMX run_dir already exists; it was not modified.')
            os.close(parent_fd)
            parent_fd = child_fd
    finally:
        os.close(parent_fd)
    # strmout has no arbitrary-cds.lib CLI flag on older XStream versions.
    # A task-local include delegates resolution to the exact invoking mapping.
    _write_native_input(directory / 'cds.lib', 'INCLUDE ' + json.dumps(job['source']['cds_lib']) + '\n', runtime)
    _write(job)
    jobfiles.make_dir(directory, LOG_DIR, 0o755, owner='dir')           # every console / tool log of this run goes here


def _native_can_access(path, user, mode):
    if os.geteuid() == user.pw_uid:
        return os.access(str(path), mode)
    runuser = shutil.which('runuser') or shutil.which('runuser', path='/usr/sbin:/sbin')
    test = shutil.which('test', path=os.defpath)
    if not runuser or not test:
        raise ValueError('Native EMX directory validation requires the existing runuser and test utilities.')
    option = '-x' if mode == os.X_OK else '-w'
    checked = subprocess.run([runuser, '-u', user.pw_name, '--', test, option, str(path)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={'PATH': os.defpath, 'LANG': 'C', 'LC_ALL': 'C'}, timeout=10)
    return checked.returncode == 0


def _native_command(argv, runtime, queue=True, resource='emx'):
    """The shared entry of every native EMX child (hints, probes, stages): refuses an unconfirmed identity.  With
    ``queue`` (stages) the command goes behind the command wrapper (command_hook) with the ``{resource}``
    name ``resource``; probes and tool-path hints pass ``queue=False``."""
    _require_native_identity(runtime)
    # Restore exact native unset/empty/value states before the child-only setup.
    environment = runtime_config.native_environment(dict(os.environ), runtime.get('environment', {}))
    for key in list(environment):
        if key.startswith('CDS_MPS_') or key.startswith('TFGEN_ORIGINAL_'):
            del environment[key]
    environment.update(LANG='C', LC_ALL='C')
    import command_hook
    command_hook.mark_environment(environment, resource if queue else None)
    if '-nograph' in argv:                  # an own display, not the one all -nograph runs of the account share
        environment = nograph_display.environment(environment)
    wrapper = (command_hook.CHILD_SHELL +
               'TFGEN_CDS_SET="${CDS_LIC_FILE+x}"; TFGEN_CDS_VALUE="${CDS_LIC_FILE-}"; '
               'TFGEN_LM_SET="${LM_LICENSE_FILE+x}"; TFGEN_LM_VALUE="${LM_LICENSE_FILE-}"; '
               'if [ -n "$1" ]; then . "$1" || exit $?; fi; '
               'if [ -n "$2" ]; then export PATH="$2${PATH:+:$PATH}"; fi; shift 2; '
               'if [ "$TFGEN_CDS_SET" = x ]; then export CDS_LIC_FILE="$TFGEN_CDS_VALUE"; fi; '
               'if [ "$TFGEN_LM_SET" = x ]; then export LM_LICENSE_FILE="$TFGEN_LM_VALUE"; fi; '
               'export LANG=C LC_ALL=C; umask 022; exec "$@"')
    command = ['/bin/bash', '-c', wrapper, 'flux-emx-child', runtime.get('env_file') or '', ':'.join(runtime.get('helper_dirs', []))] + list(argv)
    if os.geteuid() == 0 and not runtime_config._is_root_account(runtime['user']):
        runuser = shutil.which('runuser') or shutil.which('runuser', path='/usr/sbin:/sbin')
        if not runuser:
            raise ValueError('The existing runuser utility is required for root automation.')
        command = [runuser, '-u', runtime['user'], '--'] + command
    if queue:
        command = command_hook.wrap_argv(command, resource)
        environment = command_hook.wrap_environment(environment, resource)
    return command, environment


def _resource_sample(pgid, directory, include_disk=False):
    """Sample only the owned process group; counters are sampled, not accounting totals."""
    ticks = os.sysconf('SC_CLK_TCK')
    page = os.sysconf('SC_PAGE_SIZE')
    sample = dict(process_count=0, rss_sum_bytes=0, vms_sum_bytes=0,
                  cpu_user_seconds=0.0, cpu_system_seconds=0.0,
                  read_bytes=0, write_bytes=0, io_unavailable_processes=0)
    for entry in os.scandir('/proc'):
        if not entry.name.isdigit():
            continue
        try:
            raw = Path(entry.path, 'stat').read_text(encoding='ascii')
            fields = raw[raw.rfind(')') + 2:].split()
            if int(fields[2]) != pgid:
                continue
            sample['process_count'] += 1
            sample['rss_sum_bytes'] += max(0, int(fields[21])) * page
            sample['vms_sum_bytes'] += int(fields[20])
            sample['cpu_user_seconds'] += int(fields[11]) / ticks
            sample['cpu_system_seconds'] += int(fields[12]) / ticks
            try:
                io = dict(line.split(':', 1) for line in Path(entry.path, 'io').read_text(encoding='ascii').splitlines())
                sample['read_bytes'] += int(io['read_bytes'])
                sample['write_bytes'] += int(io['write_bytes'])
            except (OSError, ValueError, KeyError):
                sample['io_unavailable_processes'] += 1
        except (OSError, ValueError, IndexError):
            continue  # Processes can exit while /proc is being inspected.
    try:
        mem = {}
        for line in Path('/proc/meminfo').read_text(encoding='ascii').splitlines():
            key, value = line.split(':', 1)
            if key in ('MemAvailable', 'SwapFree', 'SwapTotal'):
                mem[key] = int(value.split()[0]) * 1024
        sample['host_memory'] = mem
        sample['host_load_average'] = list(os.getloadavg())
        cpu = Path('/proc/stat').read_text(encoding='ascii').splitlines()[0].split()[1:]
        sample['host_cpu_ticks'] = dict(total=sum(int(v) for v in cpu[:8]), iowait=int(cpu[4]))
    except (OSError, ValueError, IndexError):
        sample['host_unavailable'] = True
    if include_disk:
        logical = allocated = count = 0
        truncated = False
        for root, dirs, files in os.walk(directory, followlinks=False):
            count += 1
            if count > 10000:
                truncated = True
                break
            for name in files:
                count += 1
                if count > 10000:
                    truncated = True
                    break
                try:
                    info = os.lstat(os.path.join(root, name))
                    if stat.S_ISREG(info.st_mode):
                        logical += info.st_size
                        allocated += info.st_blocks * 512
                except OSError:
                    continue
            if truncated:
                break
        sample['task_disk'] = dict(logical_bytes=logical, allocated_bytes=allocated,
                                   entries_examined=min(count, 10000), truncated=truncated)
    return sample


class _ResourceObserver:
    """Bounded, best-effort sampling; no command lines, environment or credentials."""
    def __init__(self, pgid, directory, stage, started):
        self.pgid, self.directory, self.started = pgid, directory, started
        self.path = Path(directory) / (stage + '-resources.jsonl')
        self.next_sample = self.next_disk = started
        self.summary = dict(sample_interval_seconds=1, samples=0, errors=0,
                            sampling_note='Sampled group sums and maxima; short-lived processes and between-sample peaks may be missed.',
                            jsonl=str(self.path))
        self.first_cpu = None
        self._created = False

    def sample(self, final=False):
        now = time.monotonic()
        if not final and now < self.next_sample:
            return
        try:
            disk = final or now >= self.next_disk
            value = _resource_sample(self.pgid, self.directory, disk)
            value.update(elapsed_seconds=round(now - self.started, 3), final=final)
            self.next_sample = now + 1
            if disk:
                self.next_disk = now + 10
            for key in ('rss_sum_bytes', 'vms_sum_bytes', 'cpu_user_seconds', 'cpu_system_seconds', 'read_bytes', 'write_bytes', 'process_count'):
                peak = 'max_sampled_' + key
                self.summary[peak] = max(self.summary.get(peak, 0), value[key])
            if 'task_disk' in value:
                self.summary['last_task_disk'] = value['task_disk']
            host = value.get('host_memory', {})
            if 'MemAvailable' in host:
                self.summary['min_host_mem_available_bytes'] = min(self.summary.get('min_host_mem_available_bytes', host['MemAvailable']), host['MemAvailable'])
            if 'host_cpu_ticks' in value:
                if self.first_cpu is None:
                    self.first_cpu = value['host_cpu_ticks']
                value['host_cpu_ticks_delta'] = {k: value['host_cpu_ticks'][k] - self.first_cpu[k] for k in ('total', 'iowait')}
                self.summary['host_cpu_ticks_delta'] = value['host_cpu_ticks_delta']
            line = json.dumps(value, sort_keys=True) + '\n'
            if not self._created:
                fd = jobfiles.create(self.path.parent, self.path.name, 0o600, owner='dir')
                with os.fdopen(fd, 'w', encoding='utf-8') as out:
                    out.write(line)
                self._created = True
            else:
                jobfiles.rewrite(self.path.parent, self.path.name, line, owner='dir', append=True)
            self.summary['samples'] += 1
        except Exception as exc:
            self.next_sample = now + 1
            self.summary['errors'] += 1
            self.summary['last_error_type'] = type(exc).__name__


def _group_members(pgid):
    """Enumerate this task's session/group; zombies are evidence, not live tasks."""
    live, zombies = [], []
    for entry in os.scandir('/proc'):
        if not entry.name.isdigit():
            continue
        try:
            raw = Path(entry.path, 'stat').read_text()
        except FileNotFoundError:
            continue
        except ProcessLookupError:
            continue
        fields = raw[raw.rfind(')') + 2:].split()
        if len(fields) < 4:
            raise RuntimeError('Unable to read process group evidence for PID {}.'.format(entry.name))
        if int(fields[2]) != pgid:
            continue
        if int(fields[3]) != pgid:
            raise RuntimeError('Process group session identity differs from the launched task.')
        (zombies if fields[0] == 'Z' else live).append(int(entry.name))
    return sorted(live), sorted(zombies)


def _cleanup_group(child, grace_seconds=1.0, kill_seconds=2.0):
    """Signal only the session created for this owned Popen, then verify live members."""
    pgid = child.pid
    evidence = dict(process_group=pgid, term_sent=False, kill_sent=False, live=[], zombies=[])
    def snapshot():
        child.poll()  # Reap the direct child promptly; zombies are not live.
        live, zombies = _group_members(pgid)
        evidence.update(live=live, zombies=zombies)
        return live
    live = snapshot()
    if live:
        try:
            os.killpg(pgid, signal.SIGTERM)
            evidence['term_sent'] = True
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + grace_seconds
        while snapshot() and time.monotonic() < deadline:
            time.sleep(.05)
        if evidence['live']:
            # A successful snapshot proves this exact session/group still exists.
            try:
                os.killpg(pgid, signal.SIGKILL)
                evidence['kill_sent'] = True
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + kill_seconds
            while snapshot() and time.monotonic() < deadline:
                time.sleep(.05)
    snapshot()
    evidence['verified_stopped'] = not evidence['live']
    return evidence


OBSERVERS = {}            # run_dir -> run_log.RunLog (set by Campaign; never part of a job record)


WAIT_LISTENERS = []       # callables (run_dir, stage, state, wrapper): 'queued' while the command wrapper (a lock, a queue)
                          # still holds a command back, 'running' when that command starts


def _tell_waiting(job, stage, state, clock):
    for listener in list(WAIT_LISTENERS):
        try:
            listener(str(job.get('run_dir')), stage, state, ' '.join(shlex.quote(str(word)) for word in clock.words))
        except Exception as exc:          # a display problem must not stop an extraction
            LOG.warning('wait listener failed: %s', exc)


def _candidate_of(job):
    return Path(str(job.get('run_dir') or '')).name or None


def _observe(job, method, *args, **kwargs):
    """Tell the run log (if one is registered for this run directory); logging never changes the run."""
    target = OBSERVERS.get(str(job.get('run_dir')))
    if target is None:
        return
    try:
        getattr(target, method)(*args, **kwargs)
    except Exception as exc:          # a log problem must not stop an extraction
        LOG.warning('run log %s failed: %s', method, exc)


class _NullPhase:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _phase(job, name, detail=None):
    target = OBSERVERS.get(str(job.get('run_dir')))
    return target.phase(name, _candidate_of(job), detail) if target is not None else _NullPhase()


def stage_log_name(stage):
    """Run-directory-relative console log of a stage: ``logs/solver.log`` for the solver and its submission, else
    ``logs/<stage>-console.log`` (the strmout run is ``logs/stream-console.log``; strmout's own log is ``logs/stream.log``)."""
    return '{}/{}'.format(LOG_DIR, 'solver.log' if stage in em_solver.stages() else stage + '-console.log')


def _run_stage(job, stage, argv, runtime, timeout, cancel_event=None, log_name=None):
    _check_inputs(job)
    import command_hook
    from cadence import last_lines
    resource = command_hook.resource_of(stage)
    command, environment = _native_command(argv, runtime, queue=resource is not None, resource=resource)
    record = dict(stage=stage, argv=list(argv), cwd=job['run_dir'], started_utc=_utc(), status='running')
    job['stages'].append(record)
    _observe(job, 'stage_begin', stage, _candidate_of(job), ' '.join(shlex.quote(str(a)) for a in argv)[:600])
    if cancel_event is not None and cancel_event.is_set():
        record.update(status='cancelled', exit_code=None, finished_utc=_utc(), seconds=0)
        _write(job)
        _observe(job, 'stage_end', stage, _candidate_of(job), 'cancelled', None, 0, None)
        raise RuntimeError('EMX {} cancelled before process launch.'.format(stage))
    log = Path(job['run_dir']) / (log_name or stage_log_name(stage))
    jobfiles.make_dir(job['run_dir'], LOG_DIR, 0o755, owner='dir')
    log_fd = jobfiles.create(log.parent, log.name, 0o644, owner='dir', read=True)
    with os.fdopen(log_fd, 'w', encoding='utf-8') as output:
        try:
            child = subprocess.Popen(command, cwd=job['run_dir'], env=environment, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            record.update(status='launch_failed', exit_code=None, finished_utc=_utc(), seconds=0, log=str(log), error=str(exc))
            _write(job)
            _observe(job, 'stage_end', stage, _candidate_of(job), 'launch_failed', None, 0, str(log), str(exc))
            raise RuntimeError('EMX {} could not launch {}: {}. See {}.'.format(stage, argv[0], exc, log)) from exc
        started = time.monotonic()
        clock = command_hook.StartClock(resource, log_fd)      # the time limit counts from the command, not from the queue
        record.update(pid=child.pid, process_group=child.pid, log=str(log))
        stopped, caught, cleanup_error = None, None, None
        observer = None
        try:
            _write(job)
            observer = _ResourceObserver(child.pid, job['run_dir'], stage, started)
            record['resources'] = observer.summary
            queued = False
            while True:
                observer.sample()
                if child.poll() is not None:
                    break
                if clock.words:
                    held = clock.running_for() is None
                    if held and not queued and clock.waited() >= 1.0:
                        queued = True
                        _tell_waiting(job, stage, 'queued', clock)
                    elif queued and not held:
                        queued = False
                        _tell_waiting(job, stage, 'running', clock)
                if cancel_event is not None and cancel_event.is_set():
                    stopped = 'cancelled'
                    break
                stopped = clock.expired(timeout)
                if stopped:
                    said = last_lines(jobfiles.read_text(log.parent, log.name))      # before the kill adds its own lines
                    break
                time.sleep(.1)
        except BaseException as exc:
            caught = exc
            stopped = 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed'
        finally:
            try:
                cleanup = _cleanup_group(child)
                record['cleanup'] = cleanup
                if not cleanup['verified_stopped']:
                    cleanup_error = 'Owned process group still has live members: {}'.format(cleanup['live'])
                elif not stopped and cleanup['term_sent']:
                    stopped = 'orphaned_children'
                    record['error'] = 'Wrapper exited while owned child processes were still running; they were stopped.'
            except BaseException as exc:
                cleanup_error = 'Could not verify owned process group cleanup: {}'.format(exc)
                record['cleanup'] = dict(process_group=child.pid, verified_stopped=False, error=str(exc))
            if observer is not None:
                observer.sample(final=True)
            record.update(exit_code=child.returncode, finished_utc=_utc(), seconds=round(time.monotonic() - started, 3),
                          status='cleanup_failed' if cleanup_error else (stopped or ('completed' if child.returncode == 0 else 'failed')))
            if clock.words:
                clock.running_for()
                record['wrapper_wait_seconds'] = round(clock.waited(), 3)      # part of ``seconds``
            if cleanup_error:
                record['error'] = cleanup_error
            _write(job)
            _observe(job, 'stage_end', stage, _candidate_of(job), record['status'], child.returncode, record['seconds'], str(log),
                     record.get('error'))
    if cleanup_error:
        raise RuntimeError('EMX {} cleanup_failed: {}. See {}.'.format(stage, cleanup_error, log)) from caught
    if caught is not None:
        raise caught
    if stopped == 'wrapper_timed_out':
        raise clock.queue_error()
    if stopped or child.returncode:
        if not stopped:
            command_hook.check_started(resource, child.returncode, jobfiles.read_text(log.parent, log.name))
        advice = (' The run exceeded its {:g} s time limit: raise "Stop a simulation after" in EM settings (Jobs).'.format(timeout)
                  if record['status'] == 'timed_out' and timeout else '')
        if record['status'] == 'timed_out':
            advice += ' Last output: {}'.format(said)
        elif not stopped:
            advice += ' Last output: {}'.format(last_lines(jobfiles.read_text(log.parent, log.name), 2))
        raise RuntimeError('EMX {} {}; exit {}.{} See {}.'.format(stage, record['status'], child.returncode, advice, log))
    return record


SOURCE_STAGE_TIMEOUT = 120
SOURCE_INIT_RETRIES = 1


def _probe_source(job, runtime, cancel_event=None):
    """Recheck native identity and every source pin immediately before export."""
    from cadence import skill
    from technology import parse_skill
    source = job['source']
    directory = Path(job['run_dir'])
    records = directory / 'source-pins.tsv'
    progress = directory / 'source-progress.log'
    lines = ['procedure(fluxEmxMark(stage) let((f) f=outfile({} \"a\") when(f fprintf(f \"%s\\n\" stage) close(f)) printf(\"FLUX_EMX_MARK:%s\\n\" stage)))'.format(skill(str(progress))),
             'fluxEmxMark(\"script_started\")',
             'procedure(fluxEmxProbe() let((lib tf cv out term pin fig figs ddview)',
             'ddSetForcedLib({})'.format(skill(source['cds_lib'])), 'ddUpdateLibList()',
             'fluxEmxMark(\"mapping_ready\")',
             'lib=ddGetObj({})'.format(skill(source['library'])),
             'unless(lib && lib~>readPath=={} error("Flux EMX source library binding changed"))'.format(skill(source['library_path'])),
             'fluxEmxMark(\"library_verified\")',
             'tf=techGetTechFile(lib)',
             'unless(tf && tf~>libName=={} error("Flux EMX attached technology changed"))'.format(skill(source['technology'])),
             'fluxEmxMark(\"technology_verified\")',
             'ddview=ddGetObj({} {} {})'.format(skill(source['library']), skill(source['cell']), skill(source['view'])),
             'unless(ddview && ddview~>readPath=={} error("Flux EMX source view binding changed"))'.format(skill(source['view_path'])),
             'fluxEmxMark("view_verified")',
             'cv=dbOpenCellViewByType({} {} {} "" "r")'.format(skill(source['library']), skill(source['cell']), skill(source['view'])),
             'unless(cv error("Flux EMX source view not found"))',
             'fluxEmxMark(\"view_opened\")',
             'out=outfile({})'.format(skill(str(records))),
             'foreach(term cv~>terminals foreach(pin term~>pins figs=pin~>fig when(figs unless(listp(figs) figs=list(figs)) foreach(fig figs fprintf(out "PIN\\t%L\\t%L\\t%L\\t%L\\n" term~>name fig~>layerName fig~>bBox pin~>accessDir)))))',
             'close(out)', 'fluxEmxMark("pins_read")', 'dbClose(cv)', 'printf("FLUX_EMX_SOURCE_SUCCESS\\n")', 't))',
             'if(errset(fluxEmxProbe() t) then exit(0) else exit(1))']
    script = directory / 'probe.il'
    _write_native_input(script, '\n'.join(lines) + '\n', runtime)
    attempt = 0
    while True:
        stage = 'source' if attempt == 0 else 'source-retry{}'.format(attempt)
        argv = [runtime['virtuoso'], '-ocean', '-nograph', '-nocdsinit', '-restore', str(script), '-log', str(directory / LOG_DIR / (stage + '-ocean.log'))]
        try:
            _run_stage(job, stage, argv, runtime, SOURCE_STAGE_TIMEOUT, cancel_event)
            break
        except Exception as exc:
            markers = jobfiles.read_text(progress.parent, progress.name).splitlines() if progress.is_file() else []
            last = markers[-1] if markers else 'not started (native initialization)'
            record = job['stages'][-1] if job.get('stages') else {}
            # Only a timeout before the read-only probe printed any marker is retried: Virtuoso
            # initialization occasionally stalls under load, and nothing native was touched yet.
            retry = (attempt < SOURCE_INIT_RETRIES and not markers and record.get('stage') == stage
                     and record.get('status') == 'timed_out' and not (cancel_event is not None and cancel_event.is_set()))
            if record:
                record['last_source_marker'] = last
                record['retried'] = retry
                _write(job)
            if retry:
                attempt += 1
                continue
            raise RuntimeError('{} Last source marker: {}.'.format(exc, last)) from exc
    if not records.is_file() or 'FLUX_EMX_SOURCE_SUCCESS' not in jobfiles.read_text(directory, stage_log_name(stage)):
        raise ValueError('Native EMX source pin verification did not create its record.')
    native = []
    for line in jobfiles.read_text(records.parent, records.name).splitlines():
        fields = line.split('\t')
        if len(fields) != 5 or fields[0] != 'PIN':
            raise ValueError('Malformed native EMX source pin evidence.')
        name, layer, bbox, directions = [parse_skill(field) for field in fields[1:]]
        native.append(dict(name=name, layer=layer, bbox=bbox, directions=directions))
    expected = [(terminal['name'], region) for terminal in job['ports']['terminals'] for region in terminal['regions']]
    if len(native) != len(expected):
        raise ValueError('Native EMX source pin count changed.')
    remaining = list(native)
    for name, region in expected:
        match = next((row for row in remaining if row['name'] == name and row['layer'] == region['layer'] and
                      all(abs(row['bbox'][i][j] - region['bbox'][i][j]) < 1e-6 for i in (0, 1) for j in (0, 1)) and
                      (region['access_direction'] is None or set(row['directions']) ==
                       (set(_DIRECTIONS) if region['access_direction'] == 'internal' else {region['access_direction']}))), None)
        if match is None:
            raise ValueError('Native source rectangle/layer/access direction differs for {}.'.format(name))
        remaining.remove(match)
    job['native_source_pins'] = native
    _write(job)


def require_numpy():
    """Reading the solver's Touchstone needs numpy: say so before the layout export and the solve, not after."""
    import sys
    try:
        import numpy  # noqa: F401
    except ImportError as exc:
        raise RuntimeError('This Python has no numpy, so the EM results could not be read: {}. Install numpy there, or set '
                           'TFGEN_PYTHON in flux_config.sh to a Python with numpy and Tk.'.format(sys.executable)) from exc


def export_layout(job, runtime, cancel_event=None):
    """Export only the frozen source; verify real property1 rather than TEXT."""
    if job.get('status') != 'prepared':
        raise ValueError('Only a prepared EMX job may export a new layout.')
    require_numpy()
    _check_inputs(job)
    with _phase(job, 'export', 'source check, strmout to GDS, GDS audit; run dir {}'.format(job['run_dir'])):
        _create_run(job, runtime)
        try:
            _probe_source(job, runtime, cancel_event)
            _run_stage(job, 'stream', job['stream_argv'], runtime, 120, cancel_event)
            with _phase(job, 'gds-audit', job['outputs']['gds']):
                job['gds_audit'] = audit_gds(job['outputs']['gds'], job['ports'], job['source']['cell'])
                if job.get('connectivity_spec'):
                    import magconn
                    report = magconn.check_gds(job['outputs']['gds'], job['connectivity_spec'], top=job['source']['cell'],
                                               process_file=(job['inputs'].get('process_file') or {}).get('path'))
                    job['gds_audit']['connectivity'] = report
                    if not report['ok']:
                        raise ValueError('Streamed GDS connectivity (%s): %s' % (report['method'], '; '.join(report['problems'][:4])))
            job['status'] = 'exported'
        except Exception as exc:
            job.update(status='export_failed', error=str(exc))
            _write(job)
            raise
    _write(job)
    return job


def _frequency_tokens(text, port_count):
    """The printed frequency token of every record of a classic Touchstone text (first token of each record)."""
    tokens = []
    for line in text.splitlines():
        line = line.split('!', 1)[0].strip()
        if line and not line.startswith('#') and not line.startswith('['):
            tokens.extend(line.split())
    return tokens[::1 + 2 * port_count * port_count]


def read_touchstone(path, port_count, frequencies=None):
    """Read finite classic Touchstone S RI/MA/DB with exact complete records.

    The format checks and the per-value arithmetic are the vendored ``touchstone.read(strict=True)``.  What stays here: the symlink-safe file read (``jobfiles.read_text_file``) and the exact
    requested-frequency matching by the printed precision of each token (Decimal), with its EMX messages."""
    from _vendor.vco_shared import touchstone          # needs numpy: imported where Touchstone is read / written
    text = jobfiles.read_text_file(path, 'ascii')
    tokens = _frequency_tokens(text, port_count)
    option = [line.split('!', 1)[0].strip()[1:].upper().split() for line in text.splitlines()
              if line.split('!', 1)[0].strip().startswith('#')]
    scale = {'HZ': 1, 'KHZ': 1e3, 'MHZ': 1e6, 'GHZ': 1e9}.get(option[0][0] if option and option[0] else None)
    own = None
    if frequencies is not None and scale is not None:
        # Flux's rule: with requested frequencies the file order is not checked (the matching below decides), but
        # the vendored reader checks "strictly increasing" unless it is given frequencies; pass the file's own printed
        # frequencies (what Flux reports as frequency_hz) so only the format and value checks apply here.
        try:
            own = [float(token.replace('D', 'E').replace('d', 'e')) * scale for token in tokens]
        except ValueError:
            own = None                       # the reader reports the invalid number
    network = touchstone.read(str(path), ports=port_count, strict=True, frequencies=own)
    decimal_scale = Decimal(str(scale))
    rows = []
    for index, token in enumerate(tokens):
        frequency = float(network.freq_hz[index])
        try:
            printed = Decimal(token.replace('D', 'E').replace('d', 'e'))
            decimal_frequency = printed * decimal_scale
            resolution = Decimal(1).scaleb(printed.as_tuple().exponent) * decimal_scale
        except (InvalidOperation, ValueError, OverflowError) as exc:
            raise ValueError('Invalid Touchstone frequency precision.') from exc
        rows.append(dict(frequency_hz=frequency, reported_frequency_hz=frequency,
                         frequency_token=token, frequency_resolution_hz=float(resolution),
                         _decimal_frequency=decimal_frequency, _decimal_resolution=resolution,
                         s=network.s[index].tolist()))
    if frequencies is not None:
        if len(rows) != len(frequencies):
            raise ValueError('EMX did not return every exact requested frequency: point count differs.')
        requested = [Decimal(format(float(f), '.17g')) for f in frequencies]
        used = set()
        for index, row in enumerate(rows):
            half = row['_decimal_resolution'] / 2
            matches = [i for i, value in enumerate(requested) if abs(value - row['_decimal_frequency']) <= half]
            if len(matches) > 1:
                raise ValueError('Ambiguous Touchstone frequency {}: multiple requested points fall in its printed precision interval.'.format(row['frequency_token']))
            if not matches or matches[0] != index or matches[0] in used:
                raise ValueError('EMX did not return every exact requested frequency in order; unmatched printed frequency {}.'.format(row['frequency_token']))
            used.add(matches[0])
            row['requested_frequency_hz'] = float(frequencies[index])
            row['frequency_hz'] = float(frequencies[index])
    for row in rows:
        del row['_decimal_frequency'], row['_decimal_resolution']
    return dict(reference_ohms=network.z0, port_count=port_count, rows=rows)


def _inverse(matrix):
    n = len(matrix)
    a = [list(row) + [complex(i == j) for j in range(n)] for i, row in enumerate(matrix)]
    for column in range(n):
        pivot = max(range(column, n), key=lambda row: abs(a[row][column]))
        if abs(a[pivot][column]) < 1e-18:
            raise ValueError('The extracted network cannot be converted to open-circuit Z at this frequency.')
        a[column], a[pivot] = a[pivot], a[column]
        value = a[column][column]
        a[column] = [v / value for v in a[column]]
        for row in range(n):
            if row != column:
                factor = a[row][column]
                a[row] = [x - factor * y for x, y in zip(a[row], a[column])]
    return [row[n:] for row in a]


def _pin_metric(z, omega, metric, idx):
    if omega <= 0:
        # DC: no reactance, so L, Q and k are undefined at 0 Hz.
        return None
    def pair(a, b):
        return z[a][a] + z[b][b] - z[a][b] - z[b][a]
    if metric == 'k':
        p, q, r, t = idx
        z1, z2 = pair(p, q), pair(r, t)
        l1, l2 = z1.imag / omega, z2.imag / omega
        zm = z[p][r] - z[p][t] - z[q][r] + z[q][t]
        return (zm.imag / omega) / math.sqrt(l1 * l2) if l1 > 0 and l2 > 0 else None
    zd = pair(*idx)
    if metric in ('L', 'Lp', 'Ls'):
        return zd.imag / omega * 1e9
    return zd.imag / zd.real if zd.real != 0 else None


COND_LIMIT = 300.0      # cond_1(I - S) above which open-circuit pin metrics are marked untrusted


def summarize_network(network, ports, metric_specs=None):
    """Open-circuit differential winding L/Q and signed mutual coupling.

    ``metric_specs`` (``[{key, metric, pins}]``) adds metrics on explicitly
    chosen pins; they appear per sample under ``pin_metrics`` (L in nH).  Ground pins the solver wrote as ports are
    shorted first, so the numbers mean the same for every solver.
    """
    network = _ground_extra_ports(network, len(ports['signals']))
    n = network['port_count']
    indices = {name: i for i, name in enumerate(ports['signals'])}
    specs, spec_errors = [], {}
    for spec in metric_specs or []:
        missing = [pin for pin in spec['pins'] if pin not in indices]
        if missing:
            spec_errors[spec['key']] = 'pins %s are not driven signal pins of this network' % ', '.join(missing)
        else:
            specs.append((spec['key'], spec['metric'], [indices[pin] for pin in spec['pins']]))
    pairs = {}
    for terminal in ports['terminals']:
        if terminal['name'] in indices and terminal.get('winding') and terminal.get('endpoint') in ('positive', 'negative'):
            pairs.setdefault(terminal['winding'], {})[terminal['endpoint']] = indices[terminal['name']]
    pairs = {name: (ends['positive'], ends['negative']) for name, ends in pairs.items() if set(ends) == {'positive', 'negative'}}
    rows = []
    for sample in network['rows']:
        s = sample['s']
        omega = 2 * math.pi * sample['frequency_hz']
        row = dict(frequency_hz=sample['frequency_hz'], windings={})
        for key in ('requested_frequency_hz', 'reported_frequency_hz', 'frequency_token', 'frequency_resolution_hz'):
            if key in sample:
                row[key] = sample[key]
        if omega <= 0:
            # DC (0 Hz): a winding isolated from ground has no open-circuit Z, and
            # L/Q/k are undefined without reactance. The SNP keeps the DC data.
            row['dc'] = True
            if specs:
                row['pin_metrics'] = {key: None for key, _metric, _idx in specs}
            rows.append(row)
            continue
        a = [[complex(i == j) - s[i][j] for j in range(n)] for i in range(n)]
        try:
            inv = _inverse(a)
        except ValueError as exc:
            # A singular I - S at one frequency (floating conductor) skips that point, never the whole extraction.
            row.update(skipped=str(exc), untrusted=True)
            if specs:
                row['pin_metrics'] = {key: None for key, _metric, _idx in specs}
            rows.append(row)
            continue
        # Conditioning of the open-circuit Z: cond_1(I - S); above COND_LIMIT the open-circuit
        # metrics of floating conductors lose their digits (Q far from the CT-grounded result)
        # and the point is marked untrusted.
        norm = lambda m: max(sum(abs(m[i][j]) for i in range(n)) for j in range(n))
        row['cond_open_z'] = norm(a) * norm(inv)
        row['untrusted'] = row['cond_open_z'] > COND_LIMIT
        z = [[network['reference_ohms'] * sum((complex(i == k) + s[i][k]) * inv[k][j] for k in range(n))
              for j in range(n)] for i in range(n)]
        for name, (p, q) in pairs.items():
            zd = z[p][p] + z[q][q] - z[p][q] - z[q][p]
            if omega <= 0:
                row['windings'][name] = dict(resistance_ohms=zd.real, reactance_ohms=zd.imag,
                                              inductance_h=None, q=None)
                continue
            row['windings'][name] = dict(resistance_ohms=zd.real, reactance_ohms=zd.imag,
                                          inductance_h=zd.imag / omega, q=zd.imag / zd.real if zd.real != 0 else None)
        if 'P' in pairs and 'S' in pairs and omega > 0:
            p, q = pairs['P']; r, t = pairs['S']
            zm = z[p][r] - z[p][t] - z[q][r] + z[q][t]
            lp, ls = row['windings']['P']['inductance_h'], row['windings']['S']['inductance_h']
            mutual = zm.imag / omega
            row.update(mutual_inductance_h=mutual, coupling_k=mutual / math.sqrt(lp * ls) if lp > 0 and ls > 0 else None)
        if specs:
            row['pin_metrics'] = {key: _pin_metric(z, omega, metric, idx) for key, metric, idx in specs}
        rows.append(row)
    return dict(definition='Z differential winding pairs, every other signal/TAP open; ' +
                (('fixed Ground pins remain zero' if ports['grounds'] else 'no physical Ground pins; implicit proc stack-bottom reference') if ports['protocol'] == 'fixed_ground_pins' else 'the explicit local-return pin protocol is retained'),
                signal_order=ports['signals'], ground_protocol=ports['protocol'], samples=rows,
                **({'pin_metric_errors': spec_errors} if spec_errors else {}))


def touchstone_ports(ports):
    """How many ports the Touchstone of a port contract has: its include list (campaigns: every pin, grounds too;
    Passive_TOP: the signals); records without that list: the signals."""
    return len(ports.get('included') or ports['signals'])


def _ground_extra_ports(network, count):
    """The network of the first ``count`` ports with every further port (a ground pin that the solver wrote as a port)
    shorted to the reference, as EMX holds its ground pins: S' = Sss - Ssg (1 + Sgg)^-1 Sgs."""
    n = network['port_count']
    if n <= count:
        return network
    rows, more = [], range(count, n)
    for sample in network['rows']:
        s = sample['s']
        try:
            inv = _inverse([[complex(i == j) + s[i][j] for j in more] for i in more])
        except ValueError as exc:
            raise ValueError('The ground ports cannot be shorted at {:g} Hz: {}'.format(sample['frequency_hz'], exc)) from exc
        size = range(n - count)
        rows.append(dict(sample, s=[[s[i][j] - sum(s[i][count + a] * inv[a][b] * s[count + b][j] for a in size for b in size)
                                     for j in range(count)] for i in range(count)]))
    return dict(network, port_count=count, rows=rows)


def _launch_solver(job, runtime, cancel_event):
    """Run the solver stage: locally, or run.sh through the submission program (a managed child; it returns when the
    server job ends, so it is neither backgrounded nor detached)."""
    solver = job.get('solver', 'emx')
    execution = job.get('execution') or {}
    mode = execution.get('mode', 'local')
    timeout = job['resources']['timeout_seconds']
    if mode == 'local' and solver == 'emx':
        return _run_stage(job, 'emx', job['emx_argv'], runtime, timeout, cancel_event)
    submission = None if mode == 'local' else em_solver.submissions().get(mode)
    if mode != 'local' and submission is None:
        raise ValueError('This job runs in mode {!r}, which is not available here.'.format(mode))
    line = job['command_line'] if solver != 'emx' else em_solver.shell_line(job['emx_argv'])
    job['command_line'] = line
    jobfiles.replace(job['run_dir'], 'run.sh', em_solver.run_script_text(line), 0o755, owner='dir')
    if submission is not None:
        return _run_stage(job, submission.prefix, execution[submission.prefix + '_argv'], runtime, timeout, cancel_event,
                          log_name=execution.get('log', LOG_DIR + '/solver.log'))
    return _run_stage(job, solver, ['/bin/bash', './run.sh'], runtime, timeout, cancel_event)


def _import_profile(job, count):
    """Locate the solver's Touchstones (its result-file pattern), import every one, n = 0 is the primary."""
    solver = job['solver']
    info = job[solver]
    label = em_solver.solver_label(solver, {solver: info.get('settings')})
    found = em_solver.locate_sparam(info['work_dir'], info['sparam'], count, info['corners'], info['temperatures_c'],
                                    info.get('result_pattern') or em_solver.DEFAULT_RESULT_PATTERN, label)
    results, primary = [], None
    for item in found['results']:
        if item['ports'] != count:
            raise ValueError('{} wrote {} ({} ports) but the job defines {} excited ports.'.format(label, item['path'], item['ports'], count))
        network = read_touchstone(item['path'], count)
        entry = dict(item, frequencies_hz=[r['frequency_hz'] for r in network['rows']], sha256=_hash_job(item['path']))
        results.append(entry)
        if primary is None:
            primary = network
    by_pattern = found['how'] in ('corner/temperature/n', 'pattern')
    expected = len(info['corners']) * len(info['temperatures_c'])
    if found['how'] == 'corner/temperature/n' and len(results) < expected:
        job['warnings'].append('{} wrote {} of {} corner/temperature results; found: {}.'.format(
            label, len(results), expected, ', '.join('{} {:g}C n={}'.format(r['corner'], r['temperature_c'], r['n']) for r in results)))
    if not by_pattern:
        job['warnings'].append('{} result found by fallback name match ({}): {}.'.format(label, found['how'], found['path']))
    job['outputs']['touchstone'] = found['path']
    job[solver + '_results'] = results
    job['frequencies_hz'] = results[0]['frequencies_hz']
    grid = job['effective_settings'].get('frequencies_hz') or []
    if grid and [round(f) for f in grid] != [round(f) for f in job['frequencies_hz']]:
        job['warnings'].append('{} returned {} frequency points, not the requested grid of {}.'.format(label, len(job['frequencies_hz']), len(grid)))
    job['effective_settings']['frequencies_hz'] = job['frequencies_hz']
    return primary


def run_job(job, runtime, cancel_event=None):
    """Run one prepared/exported job synchronously in a worker, never ModelGen."""
    if job.get('status') == 'prepared':
        export_layout(job, runtime, cancel_event)
    if job.get('status') != 'exported':
        raise ValueError('EMX job is not exported or has already reached a terminal state.')
    if _hash_job(job['outputs']['gds']) != job['gds_audit']['sha256']:
        raise ValueError('The audited native-pin GDS changed before EMX execution.')
    solver = job.get('solver', 'emx')
    mode = (job.get('execution') or {}).get('mode', 'local')
    try:
        job['status'] = 'running'
        _write(job)
        if solver == 'emx' and mode == 'local':
            _run_stage(job, 'version', [job['inputs']['emx_executable']['path'], '--version'], runtime, 30, cancel_event)
            job['tool_version'] = jobfiles.read_text(job['run_dir'], stage_log_name('version')).strip()[:4096]
        else:
            note = solver if mode == 'local' else 'submitted ' + em_solver.submissions()[mode].where.strip()
            job['tool_version'] = 'not queried ({})'.format(note)
        if solver == 'emx':
            job['command_line'] = em_solver.shell_line(job['emx_argv'])
        with _phase(job, 'solve', job.get('command_line')):
            _launch_solver(job, runtime, cancel_event)
        count = touchstone_ports(job['ports'])
        with _phase(job, 'import', job['outputs']['touchstone']):
            if solver != 'emx':
                network = _import_profile(job, count)
            else:
                network = read_touchstone(job['outputs']['touchstone'], count, job['frequencies_hz'])
            _observe(job, 'path', 'touchstone result', job['outputs']['touchstone'], None, _candidate_of(job))
        with _phase(job, 'validate', 'S-parameter summary (L/Q/k)'):
            summary = summarize_network(network, job['ports'], job.get('metric_specs'))
        skipped = [row['frequency_hz'] for row in summary['samples'] if row.get('skipped')]
        if skipped:
            job['warnings'].append('Open-circuit Z is singular at %s Hz; those points have no L/Q (the SNP is complete).'
                                   % ', '.join('%g' % f for f in skipped))
        job.update(status='completed', completed_utc=_utc(), network_summary=summary,
                   output_sha256={key: _hash_job(path) for key, path in job['outputs'].items()})
        if any((value['inductance_h'] is not None and value['inductance_h'] <= 0) or value['resistance_ohms'] <= 0
               for sample in summary['samples'] for value in sample['windings'].values()):
            job['warnings'].append('A sampled winding has non-positive differential L/R; inspect port reference, geometry and resonance before optimization.')
        _check_inputs(job)
    except Exception as exc:
        state = job['stages'][-1].get('status') if job.get('stages') else None
        job.update(status=state if state in ('cancelled', 'timed_out') else 'failed', error=str(exc), completed_utc=_utc())
        _write(job)
        raise
    _write(job)
    return job


def _rename_in_directory(source, target):
    """rename relative to one opened directory (the two names are in the same directory)."""
    dfd = os.open(str(Path(source).parent), os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0))
    try:
        os.rename(Path(source).name, Path(target).name, src_dir_fd=dfd, dst_dir_fd=dfd)
    finally:
        os.close(dfd)


def write_touchstone(path, network, comment):
    """Write a classic RI Touchstone with the exact frequencies of its input rows.  The text is the vendored
    ``touchstone.format_lines`` (byte-identical to Flux's former writer); the file is still created exclusively and
    owned by the directory owner (``jobfiles.create``), which ``touchstone.write`` does not do."""
    import numpy as np
    from _vendor.vco_shared import touchstone
    path = Path(path)
    freq = [row['frequency_hz'] for row in network['rows']]
    s = np.array([row['s'] for row in network['rows']], dtype=complex).reshape(len(freq), network['port_count'],
                                                                                network['port_count'])
    with os.fdopen(jobfiles.create(path.parent, path.name, 0o644, owner='dir'), 'w', encoding='ascii') as stream:
        stream.writelines(touchstone.format_lines(freq, s, network['reference_ohms'], comment))


def _frequency_segment(job, frequencies, directory):
    """Reuse the audited GDS and identical solve settings for one exact subset."""
    segment = copy.deepcopy({key: value for key, value in job.items() if key != 'frequency_segments'})
    touchstone = str(directory / Path(job['outputs']['touchstone']).name)
    original = job['emx_argv'][:-len(job['frequencies_hz'])]
    argv = ['--s-file=' + touchstone if arg.startswith('--s-file=') else arg for arg in original]
    argv.extend(format(f, '.17g') for f in frequencies)
    segment.update(status='exported', run_dir=str(directory), stages=[], frequencies_hz=frequencies,
                   emx_argv=argv)
    segment['effective_settings']['frequencies_hz'] = frequencies
    segment['outputs']['touchstone'] = touchstone
    return segment


def run_frequency_segments(job, runtime, batch_size, before_solve=None):
    """Solve disjoint exact frequency batches on one audited layout and combine the native S records."""
    if type(batch_size) is not int or batch_size < 2:
        raise ValueError('EMX frequency batches require at least two points per batch.')
    if job.get('solver', 'emx') != 'emx':
        raise ValueError('Frequency batching is EMX only; {} sweeps its own frequencies.'.format(em_solver.solver_label(job['solver'])))
    frequencies = job['frequencies_hz']
    if len(frequencies) <= batch_size:
        if job.get('status') == 'prepared':
            export_layout(job, runtime)
        if before_solve:
            before_solve()
        return run_companion(job, runtime) if job.get('companion_of') else run_job(job, runtime)
    if job.get('status') == 'prepared':
        export_layout(job, runtime)
    if job.get('status') != 'exported':
        raise ValueError('Frequency batching requires an exported EMX job.')
    if job.get('companion_of'):
        _create_run(job, runtime)
    job.update(status='running', frequency_segments=[])
    _write(job)
    count = len(job['ports']['signals'])
    rows, impedance = [], None
    try:
        for offset in range(0, len(frequencies), batch_size):
            subset = frequencies[offset:offset + batch_size]
            directory = Path(job['run_dir']) / ('segment-%03d' % (offset // batch_size + 1))
            segment = _frequency_segment(job, subset, directory)
            _create_run(segment, runtime)
            if before_solve:
                before_solve()
            run_job(segment, runtime)
            native = read_touchstone(segment['outputs']['touchstone'], count, subset)
            if impedance is not None and (native['reference_ohms'] != impedance or
                                          job['tool_version'] != segment['tool_version']):
                raise ValueError('EMX frequency segments disagree on reference impedance or tool version.')
            impedance = native['reference_ohms']
            rows.extend(native['rows'])
            job['tool_version'] = segment['tool_version']
            stage = next(s for s in segment['stages'] if s['stage'] in em_solver.stages())
            job['frequency_segments'].append(dict(job=str(directory / 'job.json'), frequencies_hz=subset,
                                                  argv=segment['emx_argv'], outputs=segment['outputs'],
                                                  output_sha256=segment['output_sha256'], seconds=stage['seconds'],
                                                  peak_sampled_rss_bytes=stage['resources']['max_sampled_rss_sum_bytes']))
            _write(job)
        network = dict(reference_ohms=impedance, port_count=count, rows=rows)
        path = Path(job['outputs']['touchstone'])
        target = path.with_name(path.name + '.tmp')
        write_touchstone(target, network, 'Exact frequency records from native EMX segments. See job.json.')
        read_touchstone(target, count, frequencies)
        _check_inputs(job)
        _rename_in_directory(target, path)
        job.update(status='completed', completed_utc=_utc(),
                   network_summary=summarize_network(network, job['ports'], job.get('metric_specs')),
                   output_sha256={key: _hash_job(value) for key, value in job['outputs'].items()})
    except Exception as exc:
        job.update(status='failed', completed_utc=_utc(), error=str(exc))
        _write(job)
        raise
    _write(job)
    return job


def prepare_companion(job, keep, run_dir, drop_modes=True):
    """A companion few-port solve of a completed job: the same streamed GDS and settings, only the driven
    pins in ``keep`` (and the job's grounds) as ports; differential modes dropped (``drop_modes``).  The GDS must be
    the one the job solved (sha256).  Returns a job in state ``exported``; run it with :func:`run_companion`."""
    if job.get('solver', 'emx') != 'emx':
        raise ValueError('Companion solves are EMX only.')
    if job.get('status') != 'completed':
        raise ValueError('A companion needs a completed EMX job.')
    gds = job['outputs']['gds']
    if _hash_job(gds) != (job.get('output_sha256') or {}).get('gds') or _hash_job(gds) != job['gds_audit']['sha256']:
        raise ValueError('The job GDS changed since its solve; no companion on another layout.')
    keep = list(keep)
    signals = [name for name in job['ports']['signals'] if name in keep]
    if sorted(signals) != sorted(set(keep)):
        raise ValueError('Companion pins must be driven ports of the job: %s.' % sorted(set(keep) - set(signals)))
    ports = copy.deepcopy(job['ports'])
    rows, renamed = [], {}
    for row in ports['definitions']:
        if row.get('driven', True) and row['pin'] not in keep:
            continue
        new = dict(row, solver_name='P{:03d}'.format(len(rows)))
        renamed[row['solver_name']] = new['solver_name']
        rows.append(new)
    ports['definitions'] = rows
    ports['signals'] = signals
    ports['included'] = [renamed[name] for name in job['ports']['included'] if name in renamed]
    ports['terminals'] = [t for t in ports['terminals'] if t['name'] in keep or t['name'] in ports['grounds']]
    directory = _run_path(run_dir)
    snp = str(directory / 'response.s{}p'.format(len(signals)))
    argv, frequencies = [], [format(f, '.17g') for f in job['frequencies_hz']]
    base = list(job['emx_argv'])[:len(job['emx_argv']) - len(frequencies)]
    for token in base:
        if token.startswith(('--port=', '--include=', '--bottom=', '--s-file=')) or (drop_modes and token.startswith('--mode=')):
            continue
        argv.append(token)
    head, tail = argv[:5], argv[5:]
    head += ['--port={}={}'.format(row['solver_name'], row['label']) for row in rows]
    head += ['--include=' + name for name in ports['included']]
    head += ['--bottom=' + t['name'] for t in ports['terminals'] if t.get('contact') == 'bottom' and t['name'] in signals]
    argv = head + tail + ['--s-file=' + snp] + frequencies
    out = {k: copy.deepcopy(v) for k, v in job.items() if k not in ('stages', 'network_summary', 'output_sha256', 'tool_version',
                                                                      'completed_utc', 'error', 'frequency_segments')}
    out.update(status='exported', run_dir=str(directory), ports=ports, emx_argv=argv, stages=[], warnings=[],
               outputs=dict(gds=gds, touchstone=snp), metric_specs=[],
               companion_of=dict(run_dir=job['run_dir'], touchstone_sha256=job['output_sha256'].get('touchstone'),
                                 kept=signals, modes_dropped=bool(drop_modes)))
    if drop_modes:
        out['effective_settings']['mode_pairs'] = []
    return out


def run_companion(job, runtime, cancel_event=None):
    """Create the companion's private run directory and solve it (the GDS is the parent's, already audited)."""
    if not job.get('companion_of'):
        raise ValueError('Not a companion job.')
    _create_run(job, runtime)
    _write(job)
    return run_job(job, runtime, cancel_event)
