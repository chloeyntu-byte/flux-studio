"""Passive_TOP chain through public entries: build, EMX, EM status, flow profile, status.json, describe.

Implementation of ``flux_api.passive_top_build`` / ``passive_top_emx`` / ``em_status`` / ``passive_top_flow`` /
``describe`` (docs/FLUX_API.md section 15).  It only wraps the existing implementation (passive_top, interface_v1,
backend, technology, nport_checks); it changes none of their behaviour.  Every entry returns a dict with ``ok``,
``status``, ``errors`` and ``warnings`` and never raises (``KeyboardInterrupt`` / ``SystemExit`` excepted).
"""
import contextlib
import copy
import hashlib
import json
from _vendor.vco_shared import edautil
import edition_data
import flux_version
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import threading
import time

BUILD_SCHEMA = 'flux.passive_top.build.v1'
EMX_SCHEMA = 'flux.passive_top.emx.v1'
EM_STATUS_SCHEMA = 'flux.em_status.v1'
PROCESS_SCHEMA = 'flux.emx.process.v1'       # emx_process.SCHEMA
PROFILE_SCHEMA = 'flux.flow.profile.v1'
FLOW_SCHEMA = 'flux.flow.result.v1'
REPORT_SCHEMA = 'flux.assembly.report.v1'      # assembly.json: the checks, and where each magnet's coil lies
CANDIDATE = 'flux.emx.candidate.v1'
STATUS_SCHEMA = 'vco.tool.status.v1'
DESCRIBE_SCHEMA = 'flux.describe.v1'
CONTRACT = 'vco.tool.contract.v1.6'
CONTRACT_REVISION = '1.6'

EXIT_OK, EXIT_FAILED, EXIT_INPUT, EXIT_CANCELLED = 0, 1, 2, 3
INPUT_CODES = frozenset(['invalid_profile', 'invalid_input', 'invalid_interface', 'missing_dependency', 'native_unavailable',
                         'invalid_technology', 'invalid_native', 'profile_unreadable', 'run_dir_busy', 'command_wrapper_failed',
                         'spectre_unavailable'])
EMX_MODES = ('solve', 'none')
STAGE_KIND = 'em'       # contract v1.5 item 2: Passive_TOP assembly and EMX
EMX_QUEUE_WAIT = 12 * 60 * 60


class Cancelled(KeyboardInterrupt):
    """The run was cancelled (SIGTERM or control/cancel); a KeyboardInterrupt so that the EMX stage runner stops its owned process groups."""


def _issue(code, message, part='flow', **extra):
    return dict(part=part, code=code, message=message, fields=[], **extra)


def _exc_issue(exc, code, part='flow'):
    import command_hook
    code = command_hook.error_code(exc, code)
    return _issue(code, '%s: %s' % (type(exc).__name__, exc), part=part)


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, indent=1, sort_keys=False, default=str, allow_nan=False) + '\n'
    edautil.atomic_write_text(str(path), text, mode=0o644)
    return str(path)


def _read_json(path):
    return json.loads(Path(path).read_text())


def _public(value):
    """JSON copy without private (underscore) keys and non-finite numbers."""
    if isinstance(value, dict):
        return {k: _public(v) for k, v in value.items() if not str(k).startswith('_')}
    if isinstance(value, (list, tuple)):
        return [_public(v) for v in value]
    if isinstance(value, float) and (value != value or value in (float('inf'), float('-inf'))):
        return None
    return value


# ---------------------------------------------------------------------------------------------------- inputs
def _load_interface(iface):
    if isinstance(iface, (str, Path)):
        return _read_json(iface), str(Path(iface).resolve())
    if isinstance(iface, dict):
        return copy.deepcopy(iface), None
    raise ValueError('iface must be a vco.interface.v1 dict or a path to one.')


def _resolve_technology(technology):
    """Raw technology dict from a path, a flux.technology.snapshot.v1 or a raw technology dict (None stays None)."""
    if technology is None:
        return None
    if isinstance(technology, (str, Path)):
        technology = _read_json(technology)
    if not isinstance(technology, dict):
        raise ValueError('technology must be a dict or a path to a technology / snapshot JSON.')
    if technology.get('schema') == 'flux.technology.snapshot.v1':
        if '_tech' not in technology:
            raise ValueError('The technology snapshot has no _tech.')
        return technology['_tech']
    if 'layers' not in technology:
        raise ValueError('technology must be a Flux technology snapshot or a technology dict with layers.')
    return technology


@contextlib.contextmanager
def _environment(updates):
    """Set the variables for the duration of a block (None values are skipped); restores the previous state."""
    saved = {}
    try:
        for key, value in (updates or {}).items():
            if value is None:
                continue
            saved[key] = os.environ.get(key)
            os.environ[key] = str(value)
        yield
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def _native_env(native):
    """TFGEN_* variables a native context implies (an explicit variable already in the environment wins)."""
    updates = {}
    mapping = (('virtuoso', 'TFGEN_VIRTUOSO'), ('cadence_env', 'TFGEN_CADENCE_ENV'), ('spectre', 'TFGEN_SPECTRE'),
               ('emx', 'TFGEN_EMX'), ('design_root', 'TFGEN_DESIGN_ROOT'), ('account', 'TFGEN_RUN_USER'))
    for key, name in mapping:
        if native.get(key) and not os.environ.get(name):
            updates[name] = native[key]
    if native.get('workspace') and not os.environ.get('TFGEN_DESIGN_ROOT'):
        updates.setdefault('TFGEN_DESIGN_ROOT', native['workspace'])
    return updates


def _validate_native(native):
    if not isinstance(native, dict):
        return [_issue('invalid_native', 'native must be an object {workspace, library, ...}.', part='native')]
    problems = []
    for key in ('workspace', 'library'):
        if not native.get(key):
            problems.append(_issue('invalid_native', 'native.%s is required.' % key, part='native'))
    if native.get('create_library') and not native.get('tech_library'):
        problems.append(_issue('invalid_native', 'native.tech_library (the technology library to bind) is required '
                                                 'with create_library.', part='native'))
    return problems


# ---------------------------------------------------------------------------------------------------- library
def _library_source(library, path, tech_library):
    import cadence
    sk = cadence.skill
    return ('lib=ddCreateLib(%s %s)\nunless(lib error("Cannot create Flux library"))\n'
            'techBindTechFile(lib %s)\nprintf("TFGEN_SUCCESS\\n")\nexit(0)\n') % (sk(library), sk(str(path)), sk(tech_library))


def ensure_library(native, out_dir):
    """Create the OA library ``native['library']`` (bound to ``native['tech_library']``), map it in the workspace's
    cds.lib and hand the new directories to the design account when running as root.  Returns the library path.
    The library must not exist yet."""
    import cadence
    import pwd
    import runtime_config
    workspace = Path(native['workspace']).resolve()
    library = native['library']
    path = Path(native.get('library_path') or workspace / library)
    mapping = Path(native['cds_lib']).resolve() if native.get('cds_lib') else workspace / 'cds.lib'
    snapshot = cadence.configure_context(workspace=str(workspace), cds_lib=str(mapping))
    if path.exists():
        raise ValueError('The library directory %s already exists; Flux never reuses it when create_library is set.' % path)
    directory = cadence.job_dir('create_library', runtime=snapshot)
    cadence.run_skill(_library_source(library, path, native['tech_library']), workspace, directory,
                      cds_lib=str(mapping), runtime=snapshot)
    text = mapping.read_text()
    if not any(line.split()[:2] == ['DEFINE', library] for line in text.splitlines()):
        mapping.write_text(text + ('' if text.endswith('\n') or not text else '\n') + 'DEFINE %s %s\n' % (library, path))
    if os.geteuid() == 0:
        owner = pwd.getpwnam(snapshot['user'])
        for item in (path, *path.rglob('*')):
            os.chown(str(item), owner.pw_uid, owner.pw_gid)
    return path


def open_native(native, out_dir):
    """Create the library when asked, register it and read its live technology.  Returns (technology dict, notes)."""
    import backend
    import technology as technology_module
    workspace = Path(native['workspace']).resolve()
    library = native['library']
    mapping = Path(native['cds_lib']).resolve() if native.get('cds_lib') else workspace / 'cds.lib'
    if native.get('create_library'):
        ensure_library(native, out_dir)
    backend.register_library(library, workspace, mapping)
    return technology_module.load_technology(library, str(workspace), cds_lib=str(mapping))


# ---------------------------------------------------------------------------------------------------- build
def passive_top_build(iface=None, assembly=None, technology=None, out_dir=None, native=None, cell=None,
                      designs=None, options=None, write_oa=True, export_gds=True, write_interface=True, draw_only=False,
                      emx_options=None):
    """Assemble Passive_TOP; with a native context also write the OA cell and stream the GDS.

    ``iface``: vco.interface.v1 (dict or path); ``assembly``: a flux.assembly.v1 dict instead (then no interface
    section is written).  ``technology``: offline technology (path / snapshot / dict) for assemble-only runs;
    ``draw_only``: nothing will be solved, so the GDS stream needs no EMX process file.
    ``emx_options``: the options of the later solve; its explicit process file, layer map and tools serve the GDS stream too.
    ``native``: ``{workspace, library, cds_lib?, create_library?, tech_library?, library_path?, account?, virtuoso?,
    cadence_env?, spectre?}`` for the live technology, the OA cell and the GDS.  ``out_dir``: assembly.json,
    interface.flux-geometry.json, passive-stream/ are written there (created when missing).  The result carries the
    private key ``_session`` (in-memory objects for :func:`passive_top_emx`); it is not JSON.
    """
    out = dict(schema=BUILD_SCHEMA, ok=False, status='failed', errors=[], warnings=[], stage='input')
    try:
        return _build(out, iface, assembly, technology, out_dir, native, cell, designs, options, write_oa, export_gds,
                      write_interface, draw_only, emx_options)
    except Cancelled:
        raise
    except Exception as exc:
        out['errors'].append(_exc_issue(exc, 'build_failed', part='build'))
        out['status'] = 'failed'
        return out


def _build(out, iface, assembly, technology, out_dir, native, cell, designs, options, write_oa, export_gds,
           write_interface, draw_only, emx_options=None):
    import flux_api
    import interface_v1
    if (iface is None) == (assembly is None):
        out['errors'].append(_issue('invalid_input', 'Give exactly one of iface and assembly.', part='input'))
        return out
    if out_dir is None:
        out['errors'].append(_issue('invalid_input', 'out_dir is required.', part='input'))
        return out
    directory = Path(out_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    out['out_dir'] = str(directory)
    iface_data = None
    try:
        if iface is not None:
            iface_data, iface_path = _load_interface(iface)
            out['source_interface'] = iface_path
    except (OSError, ValueError) as exc:
        out['errors'].append(_exc_issue(exc, 'invalid_interface', part='input'))
        return out
    if native is not None:
        problems = _validate_native(native)
        if problems:
            out['errors'].extend(problems)
            return out
    else:
        write_oa = export_gds = False
    try:
        tech = _resolve_technology(technology)
    except (OSError, ValueError) as exc:
        out['errors'].append(_exc_issue(exc, 'invalid_technology', part='input'))
        return out
    if tech is None and native is None:
        out['errors'].append(_issue('invalid_input', 'Give a technology (offline) or a native context (live).', part='input'))
        return out
    session = dict(native=native, iface=iface_data)
    out['_session'] = session
    with _environment(_native_env(native or {})):
        if native is not None:
            out['stage'] = 'technology'
            try:
                tech = open_native(native, directory)
            except Exception as exc:
                out['errors'].append(_exc_issue(exc, 'native_unavailable', part='native'))
                return out
            out['library'] = native['library']
        session['technology'] = tech
        out['stage'] = 'assemble'
        if iface_data is not None:
            try:
                asm = interface_v1.assembly_from_interface(iface_data, designs=designs, options=options)
            except (ValueError, KeyError, TypeError) as exc:
                out['errors'].append(_exc_issue(exc, 'invalid_interface', part='input'))
                return out
        else:
            asm = copy.deepcopy(assembly)
            if designs or options:
                out['warnings'].append(_issue('inputs_ignored', 'designs / options apply to an interface; ignored for an assembly.'))
        if cell:
            asm['cell'] = cell
        if not asm.get('instances'):
            out['errors'].append(_issue('no_magnets', 'The assembly has no magnet designs.', part='assembly'))
            return out
        result = flux_api.generate_assembly(asm, tech)
        report = {k: result.get(k) for k in ('ok', 'errors', 'warnings', 'geometry_hash', 'em_dep_hash')}
        report.update(schema=REPORT_SCHEMA, cell=asm.get('cell'), units='um', magnets=[
            {k: row.get(k) for k in ('name', 'model', 'origin', 'orientation', 'bounds', 'coil_bounds')} for row in result.get('instances') or []])
        _write_json(directory / 'assembly.json', report)
        out['assembly'] = str(directory / 'assembly.json')
        out['warnings'].extend(result.get('warnings') or [])
        if not result.get('ok'):
            out['errors'].extend(result.get('errors') or [_issue('assembly_failed', 'Flux assembly rejected the input.')])
            return out
        session['result'] = result
        session['assembly'] = asm
        out.update(cell=asm.get('cell'), geometry_hash=result.get('geometry_hash'), em_dep_hash=result.get('em_dep_hash'),
                   ports=result.get('ports'), pin_count=len(result.get('pins') or []))
        out['em_status'] = 'not_solved'
        out['trusted'] = False
        if iface_data is not None and write_interface:
            written = interface_v1.write_passive(iface_data, result)
            if interface_v1.em_status(written) != 'missing':
                out['warnings'].append(_issue('em_record_kept', 'The interface already carries an EM record; it is kept '
                                                                'only if still current (see em_status).'))
            out['interface'] = _write_json(directory / 'interface.flux-geometry.json', written)
            session['written'] = written
        if native is None:
            out.update(ok=True, status='assembled', stage='done', gds=None, oa=None)
            out['warnings'].append(_issue('oa_not_written', 'No native context: assembled only, no OA cell and no GDS.'))
            return out
        out['stage'] = 'oa'
        try:
            import backend
            import passive_top
            context = backend.capture_generation_context(
                dict(asm['instances'][0]['design'], library=native['library'], cell=asm['cell']))
            session['context'] = context
            passive = None
            if write_oa:
                passive = passive_top.write_oa(result, native['library'], context, cell=asm.get('cell'))
                session['passive'] = passive
                out['oa'] = dict(library=native['library'], cell=passive['cell'], view='layout', geometry_hash=passive.get('geometry_hash'))
            if export_gds:
                if passive is None:
                    out['errors'].append(_issue('invalid_input', 'export_gds needs write_oa.', part='input'))
                    return out
                out['stage'] = 'gds'
                if draw_only:
                    import emx_adapter
                    scope = emx_adapter.drawing_only()
                else:
                    scope = contextlib.suppress()               # suppresses nothing: a no-op context
                with scope:
                    gds, audit = passive_top.export_gds(native['library'], passive['cell'], result['geometry'], context,
                                                        directory / 'passive-stream', passive=passive,
                                                        overrides=emx_options)
                out['gds'] = str(gds)
                out['gds_audit'] = audit if isinstance(audit, dict) else None
        except Cancelled:
            raise
        except Exception as exc:
            out['errors'].append(_exc_issue(exc, 'native_failed', part='native'))
            return out
    out.update(ok=True, status='built', stage='done')
    return out


# ---------------------------------------------------------------------------------------------------- capacity
def wait_for_emx_capacity(min_free_gb=50, min_mem_gib=8, max_processes=None, timeout=EMX_QUEUE_WAIT, poll=1.0, path='/'):
    """Block until the host can take one more EMX: ``min_free_gb`` free on ``path``, ``min_mem_gib`` available memory
    and fewer than ``max_processes`` emx processes (env FLUX_EMX_MAX, default 3).  Raises RuntimeError when the disk is
    short and TimeoutError after ``timeout`` seconds."""
    if max_processes is None:
        max_processes = int(os.environ.get('FLUX_EMX_MAX', '3'))
    deadline = time.monotonic() + timeout
    while True:
        if shutil.disk_usage(path).free < min_free_gb * 1024 ** 3:
            raise RuntimeError('EMX requires at least %s GiB free on %s' % (min_free_gb, path))
        with open('/proc/meminfo') as meminfo:
            available = next(int(line.split()[1]) for line in meminfo if line.startswith('MemAvailable:'))
        processes = 0
        for entry in Path('/proc').iterdir():
            if not entry.name.isdigit():
                continue
            try:
                executable = Path(os.readlink(str(entry / 'exe'))).name
            except PermissionError:
                try:
                    executable = (entry / 'comm').read_text().strip()
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    continue
            except (FileNotFoundError, ProcessLookupError):
                continue
            if executable == 'emx':
                processes += 1
        if available >= min_mem_gib * 1024 ** 2 and processes < max_processes:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError('EMX capacity unavailable: %d active, %.2f GiB available' % (processes, available / 1024 ** 2))
        time.sleep(poll)


# ---------------------------------------------------------------------------------------------------- emx
def passive_top_emx(build=None, run_dir=None, em_spec=None, emx_options=None, quick=False, spectre=True, capacity=True,
                    emx='solve', **build_args):
    """EMX of a built Passive_TOP, the nport checks and the EM record (``interface.flux.json``).

    ``build``: the dict :func:`passive_top_build` returned in this process; without it the keyword arguments of
    passive_top_build (``iface``, ``technology``, ``native``, ``out_dir`` ...) are used to build first.  ``run_dir``:
    new EMX directory (default ``<out_dir>/emx``).  ``em_spec``: ``{f_min_hz, f0_hz, f_max_hz, harmonics?}`` (default:
    the interface's passive.em_spec).  ``emx_options``: overrides of the EMX job (timeout_seconds default 14400,
    ``port_numerics``, ``frequencies_hz`` ...).  ``emx='none'``: draw only; nothing is solved and the result says
    ``em_status: not_solved``.  ``spectre``: run the Spectre causality / Q check of nport_checks.  ``capacity``:
    ``True`` (defaults), ``False`` or a dict of :func:`wait_for_emx_capacity` arguments, applied right before every
    solve.  Needs a native context (the EM cell is an OA cell).
    """
    out = dict(schema=EMX_SCHEMA, ok=False, status='failed', errors=[], warnings=[], stage='input', mode=None)
    try:
        if emx not in EMX_MODES:
            out['errors'].append(_issue('invalid_input', 'emx must be one of %s (found %r).' % (', '.join(EMX_MODES), emx), part='input'))
            return out
        if build is None:
            if emx == 'none':
                build_args.setdefault('draw_only', True)
            build_args.setdefault('emx_options', emx_options)
            build = passive_top_build(**build_args)
        elif build_args:
            out['warnings'].append(_issue('inputs_ignored', 'build was given; the build arguments are ignored.'))
        out['build'] = _public(build)
        out['warnings'].extend(build.get('warnings') or [])
        if not build.get('ok'):
            out['errors'].extend(build.get('errors') or [_issue('build_failed', 'The build did not succeed.')])
            return out
        if emx == 'none':
            out.update(ok=True, status='geometry_only', mode='geometry-only', em_status='not_solved', trusted=False,
                       interface=build.get('interface'), gds=build.get('gds'), cell=build.get('cell'), snp=None, stage='done')
            return out
        return _emx(out, build, run_dir, em_spec, emx_options, quick, spectre, capacity)
    except Cancelled:
        raise
    except Exception as exc:
        out['errors'].append(_exc_issue(exc, 'emx_failed', part='emx'))
        out['status'] = 'failed'
        return out


def selection_verdict(selection, quick):
    """``(trusted, reason)`` of an ``emx_selection.json`` receipt.  Two schemas exist: full EMX writes
    ``status: trusted | untrusted | error | running``; quick EMX writes ``status: completed`` plus a ``trust`` field
    (``trusted | untrusted | unverified (no companion)``), or ``error`` / ``running``.  ``reason`` is None when trusted."""
    status = selection.get('status')
    if quick:
        if status == 'completed':
            trust = selection.get('trust')
            return (True, None) if trust == 'trusted' else (False, 'quick trust is %r' % (trust,))
    elif status == 'trusted':
        return True, None
    detail = [str(a.get('error')) for a in selection.get('attempts') or [] if a.get('error')]
    return False, 'selection status is %r%s' % (status, ' (%s)' % '; '.join(detail[-1:]) if detail else '')


def _emx(out, build, run_dir, em_spec, emx_options, quick, spectre, capacity):
    import interface_v1
    import nport_checks
    import passive_top
    session = build.get('_session')
    if not session or 'passive' not in session or 'context' not in session:
        out['errors'].append(_issue('native_unavailable', 'passive_top_emx needs a build with a native context (OA cell '
                                                          'and GDS) made in this process.', part='emx'))
        return out
    iface = session.get('iface')
    if iface is None:
        out['errors'].append(_issue('invalid_input', 'EMX needs the interface (an assembly alone has no EM spec).', part='input'))
        return out
    result, passive, context = session['result'], session['passive'], session['context']
    spec = em_spec if em_spec is not None else (iface.get('passive') or {}).get('em_spec')
    if not isinstance(spec, dict) or not all(isinstance(spec.get(k), (int, float)) and not isinstance(spec.get(k), bool)
                                             for k in ('f_min_hz', 'f0_hz', 'f_max_hz')):
        out['errors'].append(_issue('invalid_input', 'em_spec needs numeric f_min_hz, f0_hz and f_max_hz (or the interface '
                                                     'passive.em_spec).', part='input'))
        return out
    directory = Path(run_dir).resolve() if run_dir else Path(build['out_dir']) / 'emx'
    options = dict({'timeout_seconds': 14400}, **(emx_options or {}))
    before = None
    if capacity:
        limits = capacity if isinstance(capacity, dict) else {}

        def before():
            wait_for_emx_capacity(**limits)
    native = session.get('native') or {}
    with _environment(_native_env(native)):
        out['stage'] = 'em_cell'
        em_cell = passive_top.write_em_cell(result, native['library'], context, passive)
        out['em_cell'] = dict(library=em_cell.get('library', native['library']), cell=em_cell.get('cell'),
                              view=em_cell.get('view', 'layout'))
        out['stage'] = 'emx'
        selected = interface_v1.extract_emx(iface, result, passive, em_cell, context, directory, overrides=options,
                                            em_spec=spec, spectre=False, quick=bool(quick), before_solve=before)
        out['emx_selection'] = str(directory / 'emx_selection.json')
        out['process'] = selected.get('process')
        trusted_selection, why = selection_verdict(selected, quick)
        if quick:
            path = Path(build['out_dir']) / 'interface.flux-geometry.json'
            _write_json(path, interface_v1.write_passive(iface, result))
            out.update(ok=trusted_selection, status='quick', mode='quick-emx', selection=_public(selected),
                       interface=str(path), gds=build.get('gds'), cell=passive['cell'], em_status='not_solved', trusted=False,
                       stage='done')
            if selected.get('nport_checks'):
                out['nport_checks'] = [selected['nport_checks']]
            if not out['ok']:
                out['errors'].append(_issue('emx_untrusted', 'Quick EMX is not trusted (%s). See %s.' % (why, out['emx_selection']),
                                            part='emx'))
            return out
        if not trusted_selection:
            out['status'] = 'untrusted'
            out['errors'].append(_issue('emx_untrusted', 'Flux EMX tiers failed (%s). See %s.' % (why, out['emx_selection']),
                                        part='emx'))
            return out
        meta = _read_json(directory / 'nport.json')
        out['stage'] = 'nport_checks'
        frequencies = [f / 1e9 for f in meta['frequencies_hz'] if spec['f_min_hz'] <= f <= spec['f_max_hz']]
        report = nport_checks.run_pairs(directory, frequencies, spectre=bool(spectre), out=directory / 'checks')
    path = selected['interface']
    status = interface_v1.em_status(_read_json(path))
    if selected.get('inductance_checks') is not None:
        checks_file = directory / 'inductance_checks.json'
        _write_json(checks_file, selected['inductance_checks'])
        out['inductance_checks_file'] = str(checks_file)
    out.update(interface=path, gds=build.get('gds'), cell=passive['cell'], snp=meta.get('touchstone'), mode='new-emx',
               inductance_checks=selected.get('inductance_checks'),
               nport_checks=[str(directory / 'checks' / 'nport_checks.json')],
               companion=str(Path(meta['companion']['directory']) / 'nport.json') if meta.get('companion') else None,
               nport_trusted=bool(report.get('trusted')), em_status='fresh' if status == 'current' else status)
    if not (report.get('trusted') and not report.get('errors')):
        out['status'] = 'untrusted'
        out['trusted'] = False
        out['errors'].append(_issue('nport_checks_failed', 'Flux nport checks failed. See %s.' % (directory / 'checks'), part='emx'))
        return out
    if status != 'current':
        out['status'] = 'stale'
        out['trusted'] = False
        out['errors'].append(_issue('emx_stale', 'Flux emitted a stale EM result.', part='emx'))
        return out
    out.update(ok=True, status='trusted', trusted=True, stage='done')
    return out


# ---------------------------------------------------------------------------------------------------- em_status
STATUS_NAMES = {'current': 'fresh', 'stale': 'stale', 'missing': 'missing'}


def _reasons(iface, expected_solver=None):
    """Why em_status says stale: the checks of interface_v1.em_status in its order, each as {code, message}.  This is
    diagnosis only: the verdict is interface_v1.em_status."""
    import interface_v1
    import magconn
    import passive_top
    passive = iface.get('passive') or {}
    em = passive.get('em')
    if not em:
        return [dict(code='no_em_record', message='The passive section has no EM record (never solved).')]
    reasons = []

    def add(code, message):
        reasons.append(dict(code=code, message=message))
    invalid = em.get('invalidated')
    if invalid:
        add('em_invalidated', str(invalid.get('reason') or 'The EM record was invalidated by a later write-back.'))
    selection, spec = em.get('numerics_selection'), passive.get('em_spec')
    if selection and (not spec or selection.get('band_hz') != [spec.get('f_min_hz'), spec.get('f_max_hz')]
                      or selection.get('f0_hz') != spec.get('f0_hz')
                      or selection.get('harmonics', 7) != spec.get('harmonics', 7)):
        add('em_spec_changed', 'passive.em_spec (band, f0, harmonics) differs from the solved numerics selection.')
    if em.get('assembly_hash') != passive.get('assembly_hash') and not invalid:
        add('assembly_changed', 'em.assembly_hash differs from passive.assembly_hash (another assembly than the solved one).')
    if em.get('ring_hash') != interface_v1.interface_ring_hash(iface) and not invalid:
        add('ring_changed', 'The ring hash of the present gnd_ring / vdd_ring differs from the solved one.')
    if em.get('em_dep_hash'):
        if em['em_dep_hash'] != interface_v1.em_dependency_hash(iface):
            add('em_dep_changed', 'The EM dependency (connection points, legs, keep-outs at the Passive body, rings, '
                                  'placement, designs) differs from the one solved.')
    else:
        if not em.get('interface_sections') or em['interface_sections'] != interface_v1.present_sections(iface):
            add('sections_changed', 'Legacy EM record (no em_dep_hash): the Active / top_assembly sections differ from the solved ones.')
        else:
            result_like = dict(instances=[dict(name=m['name'], design=m.get('design')) for m in passive.get('magnets') or []],
                               options=passive.get('options'))
            if em.get('assembly_inputs_hash') != interface_v1.present_inputs_hash(iface, result_like):
                add('assembly_inputs_changed', 'Legacy EM record: the assembly inputs differ from the solved ones.')
    contract, solver = passive.get('em_contract'), em.get('solver')
    if not contract or not solver or not em.get('inputs_fingerprint'):
        add('em_record_incomplete', 'The EM record lacks em_contract, solver or inputs_fingerprint.')
        return reasons
    try:
        declared = magconn.normalize_shared((passive.get('options') or {}).get('shared_ground_conductors'))
        solved = magconn.normalize_shared(contract.get('shared_ground_conductors'))
        if declared != solved:
            add('shared_ground_changed', 'The declared shared ground conductors differ from the solved whitelist.')
    except ValueError:
        add('shared_ground_invalid', 'A stored shared-ground declaration is malformed.')
    try:
        flux_ring = interface_v1.flux_ring_hash(iface, passive.get('options'))
        inputs = passive_top.em_fingerprint(passive.get('assembly_hash'), flux_ring, interface_v1.current_points(iface), contract)
        if inputs != em['inputs_fingerprint']:
            add('inputs_fingerprint_changed', 'The EM input fingerprint (geometry, rings, connection points, port contract) differs.')
        elif passive_top.digest(solver) != em.get('solver_fingerprint') or \
                passive_top.combined_fingerprint(inputs, em['solver_fingerprint']) != em.get('fingerprint'):
            add('solver_record_altered', 'The recorded solver does not match its fingerprint.')
    except Exception as exc:                                    # diagnosis must not fail the status
        add('fingerprint_unavailable', '%s: %s' % (type(exc).__name__, exc))
    problem = interface_v1.solver_problem(solver, contract, expected_solver, selection=selection)
    if problem:
        add('solver_policy', problem)
    return reasons


def em_status(iface, expected_solver=None):
    """Whether the EM result of an interface is up to date: Flux is the only judge (interface_v1.em_status).

    Returns ``{schema: flux.em_status.v1, ok, status: fresh|stale|missing, fresh, interface_status: current|stale|
    missing, reasons: [{code, message}], em_dep: {stored, present, stored_version, version}, process, hints, errors,
    warnings}``.  ``process``: the process file of the solve and how it was found (null in records without it).
    ``ok`` is false only when the interface cannot be read (``status`` is then null).  ``missing``: no EM record;
    ``stale``: a record exists but no longer matches; ``fresh``: it matches the interface and the solver policy. Never
    raises."""
    out = dict(schema=EM_STATUS_SCHEMA, ok=False, status=None, fresh=False, interface_status=None, reasons=[],
               errors=[], warnings=[])
    try:
        import interface_v1
        data, path = _load_interface(iface)
        if path:
            out['interface'] = path
        raw = interface_v1.em_status(data, expected_solver)
        out.update(ok=True, interface_status=raw, status=STATUS_NAMES.get(raw, raw), fresh=raw == 'current')
        if raw != 'current':
            out['reasons'] = _reasons(data, expected_solver)
            if raw == 'stale' and not out['reasons']:
                out['reasons'] = [dict(code='unknown', message='interface_v1.em_status reports stale.')]
        em = (data.get('passive') or {}).get('em') or {}
        try:
            present = interface_v1.em_dependency_hash(data)
        except Exception:
            present = None
        out['process'] = copy.deepcopy(em.get('process'))
        out['em_dep'] = dict(stored=em.get('em_dep_hash'), present=present, stored_version=em.get('em_dep_version'),
                             version=interface_v1.EM_DEP_VERSION)
        out['hints'] = interface_v1.em_hints(data).get('hints', [])
    except Exception as exc:
        out['errors'].append(_exc_issue(exc, 'invalid_interface', part='input'))
        out['ok'], out['status'] = False, None
    return out


def process_file(technology, native=None, emx_options=None):
    """Which EMX process file a run of this technology library would use, and how it was found; nothing is solved, no
    EMX program is started and no license is taken.

    ``native``: as in a flow profile (``workspace``, ``cds_lib``, ``cadence_env``, ``virtuoso``, ``emx``, ``account``; all
    optional here); ``emx_options``: the EMX options of the run (``process_file``, ``config_file``, ``emx_executable``).
    Returns ``flux.emx.process.v1`` ``{ok, technology, process: {path, sha256, source: auto|user, found_by, candidates,
    status, note}, searched: [line per place], errors, warnings}``; ``process`` is null when no file is found.  Never
    raises."""
    import emx_adapter
    import emx_process
    import runtime_config
    native = native or {}
    out = dict(schema=emx_process.SCHEMA, ok=False, technology=technology, process=None, searched=[], errors=[], warnings=[])
    try:
        with _environment(_native_env(native)):
            try:
                runtime = runtime_config.discover_runtime(workspace=native.get('workspace'), cds_lib=native.get('cds_lib'))
            except (OSError, ValueError, KeyError) as exc:
                # The files can be searched without Virtuoso; a run could not start like this.
                runtime = dict(workspace=native.get('workspace'))
                out['warnings'].append(_issue('runtime_unavailable', 'Searched without the Cadence environment: %s' % exc, part='native'))
            found = emx_adapter.find_process(technology, runtime, emx_options)
        out.update(ok=True, process=found['record'], searched=found['searched'])
    except emx_process.ProcessNotFound as exc:
        out['searched'] = exc.searched
        out['errors'].append(_issue('process_not_found', str(exc), part='emx'))
    except emx_process.ProcessMissing as exc:
        out['errors'].append(_issue('process_missing', str(exc), part='emx'))
    except Exception as exc:
        out['errors'].append(_exc_issue(exc, 'invalid_input', part='emx'))
    return out


# ---------------------------------------------------------------------------------------------------- status.json
class StatusFile(object):
    """``<run_dir>/status.json`` (vco.tool.status.v1): atomic writes, heartbeat every ``interval`` seconds, cancel by
    SIGTERM or a ``control/cancel`` file."""

    STAGES = (('profile', 'Profile'), ('assemble', 'Assemble Passive_TOP'), ('oa', 'Write OA cell'),
              ('gds', 'Stream GDS'), ('emx', 'EMX'), ('nport_checks', 'nport checks'), ('em_status', 'EM status'))

    def __init__(self, run_dir, profile=None, interval=10.0, version=None):
        self.dir = Path(run_dir)
        self.path = self.dir / 'status.json'
        self.interval = interval
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.cancel_requested = False
        now = self._now()
        self.data = {
            'schema': STATUS_SCHEMA, 'tool': 'flux', 'tool_version': version, 'run_id': '%s-%d' % (time.strftime('%Y%m%dT%H%M%S'), os.getpid()),
            'run_dir': str(self.dir), 'profile': str(profile) if profile else None, 'state': 'running', 'pid': os.getpid(),
            'pgid': os.getpgrp(), 'started': now, 'updated': now, 'heartbeat': now, 'progress': 0.0, 'message': 'starting',
            'stages': [dict(id=i, label=l, kind=STAGE_KIND, state='pending', progress=0.0) for i, l in self.STAGES],
            'exit_code': None,
            'outputs': {}, 'em_status': None, 'passive_trusted': False, 'errors': [], 'warnings': [], 'error': None}
        self.thread = None

    @staticmethod
    def _now():
        return time.strftime('%Y-%m-%dT%H:%M:%S%z')

    def _flush(self):
        self.data['updated'] = self._now()
        _write_json(self.path, _public(self.data))

    def start(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self._flush()
        if self.interval:
            self.thread = threading.Thread(target=self._beat, name='flux-status-heartbeat', daemon=True)
            self.thread.start()

    def _beat(self):
        control = self.dir / 'control' / 'cancel'
        while not self.stop.wait(self.interval):
            with self.lock:
                self.data['heartbeat'] = self._now()
                self._flush()
            if control.exists() and not self.cancel_requested:
                self.cancel_requested = True
                os.kill(os.getpid(), signal.SIGTERM)

    def stage(self, stage_id, state, message=None, **extra):
        with self.lock:
            for item in self.data['stages']:
                if item['id'] == stage_id:
                    if state == 'running' and not item.get('started'):
                        item['started'] = self._now()
                    if state in ('done', 'failed', 'skipped', 'cancelled'):
                        item['ended'] = self._now()
                        item['progress'] = 1.0 if state == 'done' else item.get('progress', 0.0)
                    item['state'] = state
                    item.update(extra)
            done = sum(1 for i in self.data['stages'] if i['state'] in ('done', 'skipped'))
            self.data['progress'] = round(done / float(len(self.data['stages'])), 3)
            if message:
                self.data['message'] = message
            self._flush()

    def update(self, **values):
        with self.lock:
            for key, value in values.items():
                if key == 'outputs':
                    self.data['outputs'].update({k: v for k, v in value.items() if v})
                else:
                    self.data[key] = value
            self._flush()

    def finish(self, state, errors=None, warnings=None, message=None, exit_code=None):
        self.stop.set()
        with self.lock:
            self.data['state'] = state
            self.data['exit_code'] = exit_code
            self.data['errors'] = list(errors or [])
            self.data['warnings'] = list(warnings or [])
            self.data['error'] = (self.data['errors'][0].get('message') if self.data['errors'] else None) if state != 'done' else None
            self.data['heartbeat'] = self._now()
            if state == 'done':
                self.data['progress'] = 1.0
            self.data['message'] = message or state
            for item in self.data['stages']:
                if item['state'] == 'running':
                    item['state'] = 'cancelled' if state == 'cancelled' else 'failed'
            self._flush()
        if self.thread:
            self.thread.join(timeout=2)


# ---------------------------------------------------------------------------------------------------- profile + flow
PROFILE_FIELDS = ('schema', 'interface', 'technology', 'out_dir', 'native', 'gds_check', 'emx', 'command_wrapper')


def read_profile(path):
    """Profile dict from a JSON file (or YAML when PyYAML is importable); relative paths resolve against the file."""
    path = Path(path)
    text = path.read_text()
    if path.suffix.lower() in ('.yaml', '.yml'):
        try:
            import yaml
        except ImportError:
            raise ValueError('YAML profiles need PyYAML, which is not installed; use JSON.')
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError('The profile must hold an object.')
    return data


def _absolute(value, base):
    if value in (None, ''):
        return value
    path = Path(str(value)).expanduser()
    return str(path if path.is_absolute() else (Path(base) / path).resolve())


def normalize_profile(profile, base='.'):
    """(profile with absolute paths, errors).  Fields: schema (optional), interface, technology (offline) and/or native,
    out_dir, emx {mode: solve|none, em_spec, options, quick, spectre, capacity}, gds_check {command, timeout_seconds},
    command_wrapper."""
    errors = []
    if not isinstance(profile, dict):
        return None, [_issue('invalid_profile', 'The profile must be an object.', part='profile')]
    data = copy.deepcopy(profile)
    if data.get('schema') not in (None, PROFILE_SCHEMA):
        errors.append(_issue('invalid_profile', 'Unsupported profile schema %r (supported: %s).' % (data.get('schema'), PROFILE_SCHEMA), part='profile'))
    for key in data:
        if key not in PROFILE_FIELDS:
            errors.append(_issue('invalid_profile', 'Unknown profile field %r.' % key, part='profile'))
    if not data.get('interface'):
        errors.append(_issue('invalid_profile', 'interface (a vco.interface.v1 file) is required.', part='profile'))
    if not data.get('out_dir'):
        errors.append(_issue('invalid_profile', 'out_dir is required.', part='profile'))
    if not data.get('technology') and not data.get('native'):
        errors.append(_issue('invalid_profile', 'Give technology (offline) or native (workspace, library).', part='profile'))
    emx = data.get('emx') or {}
    if not isinstance(emx, dict):
        errors.append(_issue('invalid_profile', 'emx must be an object.', part='profile'))
        emx = {}
    mode = emx.get('mode', 'solve')
    if mode not in EMX_MODES:
        errors.append(_issue('invalid_profile', 'emx.mode must be one of %s.' % ', '.join(EMX_MODES), part='profile'))
    if mode == 'solve' and not data.get('native'):
        errors.append(_issue('invalid_profile', 'emx.mode solve needs native (the EM cell is an OA cell); use mode none for '
                                                'an assemble-only run.', part='profile'))
    check = data.get('gds_check')
    if check is not None:
        command = check.get('command') if isinstance(check, dict) else None
        seconds = check.get('timeout_seconds', 3600) if isinstance(check, dict) else None
        if not isinstance(command, list) or not command or not all(isinstance(v, str) and v for v in command) or \
                isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
            errors.append(_issue('invalid_profile', 'gds_check needs command (a list of words) and a positive timeout_seconds.', part='profile'))
        elif not data.get('native'):
            errors.append(_issue('invalid_profile', 'gds_check needs native: only a native run streams a GDS.', part='profile'))
    if errors:
        return None, errors
    for key in ('interface', 'out_dir'):
        data[key] = _absolute(data[key], base)
    if isinstance(data.get('technology'), str):
        data['technology'] = _absolute(data['technology'], base)
    native = data.get('native')
    if isinstance(native, dict):
        for key in ('workspace', 'cds_lib', 'library_path', 'virtuoso', 'cadence_env', 'spectre', 'emx', 'design_root'):
            if native.get(key):
                native[key] = _absolute(native[key], base)
    data['emx'] = dict(emx, mode=mode)
    return data, []


ARTIFACT_KEYS = ('interface', 'gds', 'assembly', 'snp', 'emx_selection', 'companion')


def passive_top_flow(profile, command_wrapper=None, status_interval=10.0, install_signals=True, resume_checks=False):
    """Run a flow profile: assemble, write OA / GDS, EMX (or draw only), nport checks, em_status; writes
    ``<out_dir>/status.json`` throughout and ``<out_dir>/flow.json`` at the end.

    ``profile``: a dict, or a path to a JSON (YAML when available) profile.  Returns ``flux.flow.result.v1``
    ``{ok, status: done|failed|cancelled, exit_code, errors, warnings, stages, artifacts, em_status, trusted, process}``
    (``process``: the EMX process file of the solve and how it was found; null when nothing was solved).
    ``exit_code``: 0 done, 1 failed, 2 input or dependency problem, 3 cancelled.

    ``resume_checks``: ``out_dir`` holds a finished solve whose nport checks failed (for example Spectre did not start);
    run only the checks and em_status again on it.  Refused (``resume_refused``, exit 2, no file changed) unless
    :func:`resume_problem` finds the stored solve trusted and made from this profile."""
    import command_hook
    out = dict(schema=FLOW_SCHEMA, ok=False, status='failed', exit_code=EXIT_FAILED, errors=[], warnings=[], artifacts={},
               stages=[], em_status=None, trusted=False, process=None)
    base, source = '.', None
    try:
        if isinstance(profile, (str, Path)):
            source = Path(profile).resolve()
            base = str(source.parent)
            profile = read_profile(source)
    except (OSError, ValueError) as exc:
        out['errors'].append(_exc_issue(exc, 'profile_unreadable', part='profile'))
        out['exit_code'] = EXIT_INPUT
        return out
    data, problems = normalize_profile(profile, base)
    if problems:
        out['errors'].extend(problems)
        out['exit_code'] = EXIT_INPUT
        return out
    run_dir = Path(data['out_dir'])
    previous = None
    if resume_checks:
        try:
            previous = _read_json(run_dir / 'flow.json')
            problem = resume_problem(data, previous)
        except Exception as exc:
            problem = 'the stored run cannot be read (%s: %s)' % (type(exc).__name__, exc)
        if problem:
            out['errors'].append(_issue('resume_refused', 'Cannot continue with the checks: %s. Run the flow without '
                                                          '--resume-checks in a new out_dir.' % problem, part='profile'))
            out['exit_code'] = EXIT_INPUT
            return out
    try:
        version = flux_version.producer()['commit']
    except Exception:
        version = None
    out_dir = run_dir
    status = StatusFile(out_dir, profile=source, interval=status_interval, version=version)
    previous_handler = None
    # Precedence (contract v1.5): the option (argument here, --command-wrapper on the CLI) > VCO_COMMAND_WRAPPER > profile.
    # '' / [] from a higher source switches wrapping off and hides the lower ones.
    wrapper = command_wrapper
    if wrapper is None and command_hook.current() is None and os.environ.get(command_hook.ENV) is None:
        wrapper = data.get('command_wrapper')
    previous_wrapper = command_hook.configure(wrapper) if wrapper is not None else command_hook.current()
    if install_signals and threading.current_thread() is threading.main_thread():
        def on_term(signum, frame):
            status.cancel_requested = True
            raise Cancelled('SIGTERM')
        previous_handler = signal.signal(signal.SIGTERM, on_term)
    try:
        status.start()
        out['status_file'] = str(status.path)
        state, errors = 'failed', []
        try:
            state, errors = _resume_checks(data, status, out, previous) if resume_checks else _run_flow(data, status, out)
        except (Cancelled, KeyboardInterrupt):
            state, errors = 'cancelled', [_issue('cancelled', 'The run was cancelled.')]
        except Exception as exc:
            state, errors = 'failed', [_exc_issue(exc, 'flow_failed')]
        out['errors'] = errors
        out['status'] = state
        out['ok'] = state == 'done'
        if state == 'done':
            out['exit_code'] = EXIT_OK
        elif state == 'cancelled':
            out['exit_code'] = EXIT_CANCELLED
        else:
            codes = set(e.get('code') for e in errors)
            out['exit_code'] = EXIT_INPUT if codes and codes <= INPUT_CODES else EXIT_FAILED
        status.update(outputs=out['artifacts'], em_status=out['em_status'], passive_trusted=bool(out['trusted']))
        status.finish(state, errors, out['warnings'], exit_code=out['exit_code'])
        out['stages'] = _public(status.data['stages'])
        _write_json(run_dir / 'flow.json', _receipt(_public(out), run_dir))
    finally:
        status.stop.set()
        if previous_handler is not None:
            signal.signal(signal.SIGTERM, previous_handler)
        if wrapper is not None:
            command_hook.configure(previous_wrapper)
    return out


def _receipt(doc, directory):
    """``doc`` as written to disk (contract v1.5 item 6): ``producer``, and every path inside ``directory`` relative to
    it with its JSON pointer (RFC 6901) listed in ``relative_paths``; other paths stay absolute."""
    base = os.path.normpath(os.path.abspath(str(directory)))
    relative = []

    def walk(value, pointer):
        if isinstance(value, dict):
            return {k: walk(v, pointer + '/' + str(k).replace('~', '~0').replace('/', '~1')) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [walk(v, '%s/%d' % (pointer, i)) for i, v in enumerate(value)]
        if isinstance(value, (str, Path)) and os.path.isabs(str(value)):
            path = os.path.normpath(str(value))
            if path == base or path.startswith(base + os.sep):
                relative.append(pointer)
                return os.path.relpath(path, base)
        return value
    result = walk(doc, '')
    result.update(producer=flux_version.producer(), relative_paths=relative)
    return result


def _stage_done(status, name, ok, message=None):
    status.stage(name, 'done' if ok else 'failed', message)


def _first_file(value):
    for item in ([value] if isinstance(value, (str, Path)) else value or []):
        if item and Path(item).is_file():
            return str(item)
    return None


def _collect(out, record):
    for key in ARTIFACT_KEYS:
        if record.get(key):
            out['artifacts'][key] = record[key]
    oa = record.get('oa')
    if isinstance(oa, dict) and oa.get('cell'):
        out['artifacts']['passive_cell'] = dict(library=oa.get('library'), cell=oa['cell'], view=oa.get('view', 'layout'))
    if isinstance(record.get('em_cell'), dict):
        out['artifacts']['em_cell'] = record['em_cell']
    for key, value in (('nport_checks', record.get('nport_checks')), ('inductance_checks', record.get('inductance_checks_file'))):
        found = _first_file(value)       # listed only when the file exists
        if found:
            out['artifacts'][key] = found
    out['warnings'].extend(record.get('warnings') or [])


def _gds_check(check, build, out, folder):
    """The site's own check of the streamed GDS (a foundry DRC): ``command GDS CELL FOLDER`` before anything is solved.
    Exit code 0 passes; a result.json it writes into FOLDER goes into the receipt."""
    folder.mkdir(parents=True, exist_ok=True)
    argv = check['command'] + [str(build['gds']), str(build['cell']), str(folder)]
    with (folder / 'check.log').open('wb') as log:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = process.wait(timeout=check.get('timeout_seconds', 3600))
        except BaseException as exc:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            process.wait()
            if not isinstance(exc, subprocess.TimeoutExpired):
                raise
            code = 'timeout'
    try:
        result = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        result = None
    out['gds_check'] = dict(ok=code == 0, exit_code=code, result=result, log=str(folder / 'check.log'))
    return [] if code == 0 else [_issue('gds_check_failed', 'The check of the streamed GDS did not pass (exit %s); see %s.' % (
        code, folder / 'check.log'), part='gds')]


def _band_problem(emx, interface):
    """Why a frequency list of the profile does not reach the highest harmonic of the band, or None.  Anything else that
    is wrong with the band is reported by the solve stage."""
    import passive_top
    options = emx.get('options') or {}
    if not options.get('frequencies_hz'):
        return None
    try:
        spec = emx.get('em_spec') or _read_json(interface)['passive']['em_spec']
        low, centre, high = (float(spec[key]) for key in ('f_min_hz', 'f0_hz', 'f_max_hz'))
        extra = list(options.get('extra_frequencies_hz') or ()) + [low, centre, high]
        passive_top.emx_frequencies(extra, options['frequencies_hz'], high, spec.get('harmonics', 7),
                                    exact_limit=bool(options.get('exact_harmonic_limit')))
    except ValueError as exc:
        return str(exc) if 'does not cover harmonic' in str(exc) else None
    except (OSError, KeyError, TypeError):
        return None
    return None


def _run_flow(data, status, out):
    """The stages of a profile; returns (state, errors)."""
    emx = data['emx']
    run_dir = Path(data['out_dir'])
    status.stage('profile', 'done', 'profile ok')
    if emx['mode'] == 'solve' and emx.get('spectre', True) and not emx.get('quick'):
        import nport_checks
        status.stage('assemble', 'running', 'checking that Spectre runs')
        with _environment(_native_env(data.get('native') or {})):
            problem = nport_checks.spectre_problem()
        if problem:
            status.stage('assemble', 'failed')
            return 'failed', [_issue('spectre_unavailable', problem + '  The checks after the solve need it; nothing was drawn or '
                                     'solved.  "spectre": false under "emx" in the profile leaves that comparison out.', part='native')]
    if emx['mode'] == 'solve' and not emx.get('quick'):
        problem = _band_problem(emx, data['interface'])
        if problem:
            status.stage('assemble', 'failed')
            return 'failed', [_issue('em_band_not_covered', problem + '  Nothing was drawn or solved.', part='input')]
    status.stage('assemble', 'running', 'assembling Passive_TOP')
    build = passive_top_build(iface=data['interface'], technology=data.get('technology'), out_dir=str(run_dir),
                              native=data.get('native'), draw_only=emx['mode'] == 'none', emx_options=emx.get('options'))
    _collect(out, build)
    status.update(outputs=out['artifacts'])
    stage = build.get('stage')
    if not build.get('ok'):
        status.stage('assemble', 'failed' if stage in ('input', 'technology', 'assemble') else 'done')
        if stage in ('oa', 'gds'):
            status.stage('oa', 'failed' if stage == 'oa' else 'done')
            if stage == 'gds':
                status.stage('gds', 'failed')
        return 'failed', build.get('errors') or []
    status.stage('assemble', 'done')
    if data.get('gds_check'):
        status.stage('gds', 'running', 'checking the GDS')
        failed = _gds_check(data['gds_check'], build, out, run_dir / 'gds_check') if build.get('gds') else \
            [_issue('gds_check_failed', 'There is no streamed GDS to check.', part='gds')]
        if failed:
            status.stage('gds', 'failed')
            return 'failed', failed
    if build.get('oa'):
        status.stage('oa', 'done')
        status.stage('gds', 'done' if build.get('gds') else 'skipped')
    else:
        status.stage('oa', 'skipped')
        status.stage('gds', 'skipped')
    if emx['mode'] == 'none':
        for name in ('emx', 'nport_checks'):
            status.stage(name, 'skipped')
        status.stage('em_status', 'running')
        verdict = em_status(build['interface']) if build.get('interface') else None
        out['em_status'] = 'not_solved'
        out['trusted'] = False
        out['em_status_detail'] = verdict
        status.stage('em_status', 'done', 'drawn only; EM not solved')
        return 'done', []
    status.stage('emx', 'running', 'EMX')
    import emx_adapter

    def waiting(_run_dir, stage, state, wrapper):
        status.stage('emx', 'running', 'EMX: queued, waiting for %s' % wrapper if state == 'queued' else 'EMX: %s running' % stage)
    emx_adapter.WAIT_LISTENERS.append(waiting)
    try:
        solve = passive_top_emx(build=build, run_dir=str(run_dir / 'emx'), em_spec=emx.get('em_spec'),
                                emx_options=emx.get('options'), quick=bool(emx.get('quick')),
                                spectre=emx.get('spectre', True), capacity=emx.get('capacity', True))
    finally:
        emx_adapter.WAIT_LISTENERS.remove(waiting)
    _collect(out, solve)
    out['process'] = solve.get('process')
    out['em_status'] = solve.get('em_status')
    out['trusted'] = bool(solve.get('trusted'))
    status.update(outputs=out['artifacts'])
    if not solve.get('ok'):
        reached = solve.get('stage')
        status.stage('emx', 'failed' if reached in ('input', 'em_cell', 'emx') else 'done')
        if reached == 'nport_checks':
            status.stage('nport_checks', 'failed')
        return 'failed', solve.get('errors') or []
    status.stage('emx', 'done')
    status.stage('nport_checks', 'done' if emx.get('quick') is not True else 'skipped')
    status.stage('em_status', 'running')
    verdict = em_status(solve['interface'])
    out['em_status_detail'] = verdict
    if verdict.get('ok'):
        out['em_status'] = verdict['status']
    status.stage('em_status', 'done', 'em_status %s' % verdict.get('status'))
    if not emx.get('quick') and verdict.get('status') != 'fresh':
        return 'failed', [_issue('emx_stale', 'em_status of the written interface is %s.' % verdict.get('status'), part='em_status')]
    return 'done', []


def resume_problem(data, previous):
    """Why the checks of the run in ``out_dir`` cannot be continued (None: they can).  ``previous``: its flow.json."""
    import interface_v1
    emx, run_dir = data['emx'], Path(data['out_dir'])
    if emx['mode'] != 'solve' or emx.get('quick'):
        return 'only a full EMX run (emx.mode solve, not quick) has these checks'
    codes = [e.get('code') for e in previous.get('errors') or []]
    if previous.get('schema') != FLOW_SCHEMA or previous.get('status') != 'failed' or codes != ['nport_checks_failed']:
        return 'the stored run did not stop at the nport checks (status %s, errors %s)' % (previous.get('status'), codes)
    trusted, why = selection_verdict(_read_json(run_dir / 'emx' / 'emx_selection.json'), False)
    if not trusted:
        return 'the stored EMX is not trusted (%s)' % why
    solved, now = _read_json(run_dir / 'emx' / 'interface.flux.json'), _read_json(data['interface'])
    em = (solved.get('passive') or {}).get('em') or {}
    status = interface_v1.em_status(solved)
    if status != 'current':
        return 'the EM record of the stored run is %s' % status
    with open(em['touchstone'], 'rb') as handle:
        if hashlib.sha256(handle.read()).hexdigest() != em.get('touchstone_sha256'):
            return 'the S-parameter file differs from the one of the solve'
    if not em.get('interface_sections') or interface_v1.present_sections(now) != em['interface_sections'] \
            or not em.get('assembly_inputs_hash') or interface_v1.present_inputs_hash(now, {}) != em['assembly_inputs_hash']:
        return 'the interface of the profile changed since the solve'
    spec = emx.get('em_spec') or (now.get('passive') or {}).get('em_spec') or {}
    selection = em.get('numerics_selection') or {}
    if selection.get('band_hz') != [spec.get('f_min_hz'), spec.get('f_max_hz')] or selection.get('f0_hz') != spec.get('f0_hz') \
            or selection.get('harmonics', 7) != spec.get('harmonics', 7):
        return 'em_spec changed since the solve'
    options = emx.get('options') or {}
    if not set(options.get('frequencies_hz') or []) <= set(em.get('frequencies_hz') or []):
        return 'the profile asks for frequencies that were not solved'
    process = options.get('process_file')
    if process and os.path.realpath(str(process)) != os.path.realpath(str((em.get('process') or {}).get('path'))):
        return 'the EMX process file of the profile is not the one of the solve'
    return None


def _resume_checks(data, status, out, previous):
    """The nport checks and em_status of a finished solve; returns (state, errors).  The receipt keeps what the first run
    wrote (artifacts, warnings, process) and says in ``checks_resumed`` which run that was."""
    import nport_checks
    emx, run_dir = data['emx'], Path(data['out_dir'])
    directory = run_dir / 'emx'

    def absolute(value):
        return str(run_dir / value) if isinstance(value, str) else value         # relative in flow.json
    out['artifacts'] = {k: absolute(v) for k, v in (previous.get('artifacts') or {}).items()}
    out['warnings'] = list(previous.get('warnings') or [])
    out['process'] = previous.get('process')
    out['em_status'] = previous.get('em_status')
    earlier = {row['id']: row for row in previous.get('stages') or []}
    out['checks_resumed'] = dict(errors=previous['errors'], producer=previous.get('producer'),
                                 solved=(earlier.get('emx') or {}).get('ended'))
    for name in ('profile', 'assemble', 'oa', 'gds', 'emx'):
        row = earlier.get(name) or {}
        status.stage(name, row.get('state') or 'done', **{k: row[k] for k in ('started', 'ended') if k in row})
    status.stage('nport_checks', 'running', 'nport checks of the stored solve')
    meta = _read_json(directory / 'nport.json')
    spec = emx.get('em_spec') or _read_json(data['interface'])['passive']['em_spec']
    frequencies = [f / 1e9 for f in meta['frequencies_hz'] if spec['f_min_hz'] <= f <= spec['f_max_hz']]
    with _environment(_native_env(data.get('native') or {})):
        report = nport_checks.run_pairs(directory, frequencies, spectre=bool(emx.get('spectre', True)), out=directory / 'checks')
    if not report.get('trusted') or report.get('errors'):
        status.stage('nport_checks', 'failed')
        return 'failed', [_issue('nport_checks_failed', 'Flux nport checks failed. See %s.' % (directory / 'checks'), part='emx')]
    status.stage('nport_checks', 'done')
    status.stage('em_status', 'running')
    verdict = em_status(str(directory / 'interface.flux.json'))
    out['em_status_detail'] = verdict
    out['em_status'] = verdict['status']
    status.stage('em_status', 'done', 'em_status %s' % verdict['status'])
    if verdict['status'] != 'fresh':
        return 'failed', [_issue('emx_stale', 'em_status of the written interface is %s.' % verdict['status'], part='em_status')]
    out['trusted'] = True
    return 'done', []


# ---------------------------------------------------------------------------------------------------- describe
API_FUNCTIONS = (
    ('catalog', 'structures, options, parameters'), ('check', 'design check'), ('generate', 'one design: geometry and pins'),
    ('generate_assembly', 'Passive_TOP assembly (in memory)'), ('passive_assemble_interface', 'Passive_TOP of an interface'),
    ('passive_top_build', 'assemble, write OA / GDS'), ('passive_top_emx', 'EMX, nport checks, EM record'),
    ('em_status', 'fresh / stale / missing of an interface EM record'), ('process_file', 'the EMX process file a run would use'),
    ('passive_top_flow', 'flow profile run'),
    ('describe', 'this capability list'), ('version', 'commit, catalog hash, em_dep version'),
    ('passive_registry', 'class registry'), ('passive_tune', 'passive auto-tune'), ('switch_structure', 'structure switch'))


# name -> (summary, usage, input files, output files, lock resources; non-empty = runs external EDA)
COMMANDS = (
    ('gui', 'the window: draw a passive, sweep and optimize it, open a Passive_TOP interface, export for the next tool, manage packs',
     'flux_cli.py gui [--design FILE] [--interface FILE | --profile FILE] [--context FILE] [--technology FILE | --example] '
     '[--command-wrapper CMD]', ['design, hand-off, interface or profile (optional)'], ['what is exported or simulated from it'],
     ['virtuoso', 'strmout', 'emx', 'spectre']),
    ('describe', 'capability list', 'flux_cli.py describe --json', [], [], []),
    ('flow', 'Passive_TOP: assemble, OA cell, GDS, EMX and nport checks (or draw only)',
     'flux_cli.py flow --profile FILE [--out-dir D] [--no-emx | --resume-checks] [--command-wrapper CMD] [--json]',
     ['profile (flux.flow.profile.v1)', 'interface (vco.interface.v1)', 'technology (offline runs)'],
     ['status.json', 'flow.json', 'assembly.json', 'interface.flux-geometry.json', 'passive-stream/ GDS',
      'emx/ (solve: interface.flux.json, Touchstone, checks)'], ['virtuoso', 'strmout', 'emx', 'spectre']),
    ('em-status', 'is the EM record of an interface fresh / stale / missing', 'flux_cli.py em-status --interface FILE [--json]',
     ['interface (vco.interface.v1)'], [], []),
    ('process-file', 'which EMX process file a run would use, and how it is found (no EMX, no license)',
     'flux_cli.py process-file --technology LIB [--workspace W] [--config F] [--process-file F] [--cadence-env F] [--json]', [], [], []),
    ('catalog', 'structures, options, parameters', 'flux_cli.py catalog --json', [], [], []),
    ('check', 'design check', 'flux_cli.py check --json --design FILE [--snapshot S]',
     ['design', 'technology snapshot (optional)'], [], []),
    ('generate', 'one design: geometry and pins', 'flux_cli.py generate --json --design FILE --snapshot S',
     ['design', 'technology snapshot'], [], []),
    ('leg-gap-range', 'drawable leg gap range of a design', 'flux_cli.py leg-gap-range --json --design FILE --snapshot S',
     ['design', 'technology snapshot'], [], []),
    ('tune', 'passive auto-tune on quick models', 'flux_cli.py tune --request FILE --out FILE [--json]',
     ['request JSON'], ['result (flux.passive.tune.v1)'], []),
    ('registry', 'class registry / optimizer space',
     'flux_cli.py registry --json [--technology FILE] [--tap-capable] [--space CLASS [--prior FILE] [--layout FILE]]',
     ['technology, prior, layout JSON (optional)'], [], []),
    ('models', 'registered models (built-in and structure packs) with their schema', 'flux_cli.py models', [], [], []),
    ('packs', 'structure and solver packs: list, install, remove, zip, verify (alone: the external structure packs)',
     'flux_cli.py packs [list | install ZIP --trust-code [--force] | remove ID [--force] | pack DIR-or-ID [--out ZIP] [--with-requires] | '
     'verify [ID]] [--json]', ['pack zip (vco.pack.v2; flux.pack.v1 is still read), pack folder or pack id'], ['pack zip (pack)'], []),
    ('preview', 'offline layout of a design (polygons, checks)',
     'flux_cli.py preview --technology FILE --design FILE --output FILE', ['technology JSON', 'design'], ['layout JSON'], []),
)


# Files handed over by hand (contract v1.6): what a command reads and writes, and the tools at the other end.  The table
# "Handing files over by hand" in docs/FLUX_API.md 15.8 shows the same rows (a test compares them).
INTERFACE = 'vco.interface.v1'
DESIGN = 'tfgen.design.v2'
SNAPSHOT = 'flux.technology.snapshot.v1'
PACK = 'vco.pack.v2'


def _takes(what, arg, required, *sources):
    return dict(_what(what), arg=arg, required=required, **{'from': list(sources)})


def _gives(what, path, *readers):
    return dict(_what(what), path=path, to=list(readers))


def _what(what):
    """A schema, or for a file without one its format."""
    return {'schema' if '.' in what else 'format': what}


_DESIGN = _takes(DESIGN, '--design', True, 'flux', 'user')
_SNAPSHOT = _takes(SNAPSHOT, '--snapshot', True, 'flux', 'layout-gen', 'user')
HANDOVER = {        # command: (reads, writes); a command that is not here handles no file of another tool
    'flow': ([_takes(PROFILE_SCHEMA, '--profile', True, 'user', 'lrcopt'),
              _takes(INTERFACE, 'profile.interface', True, 'layout-gen', 'lrcopt'),
              _takes(SNAPSHOT, 'profile.technology', False, 'flux', 'layout-gen', 'user')],
             [_gives(INTERFACE, '<out_dir>/interface.flux-geometry.json', 'layout-gen', 'rc-annot', 'lrcopt'),
              _gives(INTERFACE, '<out_dir>/emx/interface.flux.json', 'layout-gen', 'ds', 'rc-annot', 'lrcopt'),
              _gives('touchstone', 'flow.json artifacts.snp', 'ds', 'fmp', 'lrcopt'),
              _gives('flux.assembly.nport.v1', '<out_dir>/emx/nport.json', 'fmp'),
              _gives('gds', 'flow.json artifacts.gds', 'layout-gen', 'lrcopt', 'user'),
              _gives(REPORT_SCHEMA, '<out_dir>/assembly.json', 'layout-gen'),
              _gives('oa', 'flow.json artifacts.passive_cell', 'user'),
              _gives(FLOW_SCHEMA, '<out_dir>/flow.json', 'lrcopt', 'user'),
              _gives(STATUS_SCHEMA, '<out_dir>/status.json', 'user')]),
    'em-status': ([_takes(INTERFACE, '--interface', True, 'flux', 'layout-gen', 'lrcopt')],
                  [_gives(EM_STATUS_SCHEMA, 'stdout', 'lrcopt', 'user')]),
    'process-file': ([], [_gives(PROCESS_SCHEMA, 'stdout', 'lrcopt', 'user')]),
    'check': ([_DESIGN, dict(_SNAPSHOT, required=False)], []),
    'generate': ([_DESIGN, _SNAPSHOT], []),
    'leg-gap-range': ([_DESIGN, _SNAPSHOT], []),
    'preview': ([_DESIGN, _takes('flux.technology.v1', '--technology', True, 'user')], []),
    'tune': ([_takes(INTERFACE, 'request.iface', True, 'layout-gen'),
              _takes('vco.layout.leg_limits.v1', 'request.legs', False, 'layout-gen'),
              _takes(SNAPSHOT, 'request.technology', False, 'flux', 'layout-gen', 'user')],
             [_gives('flux.passive.tune.v1', '--out', 'lrcopt', 'user')]),
    'registry': ([_takes(SNAPSHOT, '--technology', False, 'flux', 'layout-gen', 'user')],
                 [_gives('flux.passive.registry.v1', 'stdout', 'lrcopt', 'user')]),
    'gui': ([_takes(DESIGN, '--design', False, 'flux', 'user'),
             _takes('ds.flux_handoff.v1', '--design', False, 'ds'),
             _takes('json', '--design', False, 'fmp', 'user'),
             _takes(INTERFACE, '--interface', False, 'layout-gen', 'flux', 'lrcopt'),
             _takes(PROFILE_SCHEMA, '--profile', False, 'lrcopt', 'flux', 'user'),
             _takes('flux.technology.v1', '--technology', False, 'user'),
             _takes('tfgen.layout.context.v1', '--context', False, 'user')],
            [_gives(DESIGN, 'Export… <cell>.design.json', 'ds'),
             _gives('touchstone', 'Export… <result>.sNp', 'ds', 'fmp'),
             _gives(CANDIDATE, 'Export… <result>-candidate.json (ports)', 'ds', 'fmp'),
             _gives(INTERFACE, 'Export… interface.flux.json', 'layout-gen', 'ds', 'rc-annot', 'lrcopt'),
             _gives('flux.assembly.nport.v1', 'Export… <cell>.nport.json', 'fmp'),
             _gives('gds', 'Export… <cell>.gds', 'layout-gen', 'user'),
             _gives(REPORT_SCHEMA, 'Export… <cell>.report.json', 'layout-gen'),
             _gives('flux.emx.campaign.v1', '<results folder>', 'fmp')]),
    'packs': ([_takes(PACK, 'install ZIP', True, 'user')], [_gives(PACK, '--out', 'user')]),
}
def _commands():
    out = {}
    for name, summary, usage, inputs, outputs, resources in COMMANDS:
        consumes, produces = HANDOVER.get(name, ((), ()))
        out[name] = dict(summary=summary, usage=usage, inputs=list(inputs), outputs=list(outputs), external_eda=bool(resources),
                         resources=list(resources), consumes=copy.deepcopy(list(consumes)), produces=copy.deepcopy(list(produces)))
    return out


def _blocks():
    """What Flux supports (None: no limit): passives of any block, the structures installed here, any process -- it is
    read from the PDK of the bound library or from a technology file."""
    import passive_registry
    return [dict(block=None, structures=sorted(passive_registry.STRUCTURE_DATA), pdks=None)]


def _depends():
    from _vendor import vco_shared
    import flux_quick
    fitter = dict(tool='fmp', version=None, commit=None, optional=True, found=False, found_version=None, use='quick_model, passive_tune / tune; schema ' + flux_quick.FMP_SCHEMA)
    try:
        root, _how = flux_quick.fmp_root()
        if root is not None:
            text = (root / 'modelpack' / '__init__.py').read_text(encoding='utf-8')
            fitter.update(found=True, found_version=re.search(r"__version__\s*=\s*['\"]([^'\"]+)", text).group(1))
    except (AttributeError, OSError, ValueError):
        pass                                        # the entry that needs it says what is wrong
    return [fitter, dict(tool='vco-shared', version=vco_shared.__version__, commit=None, optional=False, found=True,
                         use='interface, layer map, Touchstone, pack rules and theme; a copy in _vendor/')]


def describe():
    """The capability list of ``flux describe --json`` (contract v1.6)."""
    import flux_api
    import command_hook
    import interface_v1
    import pack_store
    body = flux_api.version()           # a failure is reported by the caller, never as a null version
    functions = [dict(name=name, summary=summary, available=callable(getattr(flux_api, name, None)))
                 for name, summary in API_FUNCTIONS]
    return {
        'schema': DESCRIBE_SCHEMA, 'ok': True, 'tool': 'flux', 'version': body.get('release') or body.get('commit'),
        'commit': body.get('commit'), 'dirty': body.get('dirty'), 'source': body.get('source'),
        'contract': CONTRACT, 'contract_revision': CONTRACT_REVISION,
        'schemas': {'profile': PROFILE_SCHEMA, 'status': STATUS_SCHEMA, 'flow_result': FLOW_SCHEMA, 'build': BUILD_SCHEMA,
                    'emx': EMX_SCHEMA, 'em_status': EM_STATUS_SCHEMA, 'process_file': PROCESS_SCHEMA, 'catalog': flux_api.CATALOG_SCHEMA,
                    'generate': flux_api.RESULT_SCHEMA, 'interface': INTERFACE, 'design': DESIGN, 'pack': PACK},
        'catalog_sha256': body.get('catalog_sha256'), 'em_dep_version': interface_v1.EM_DEP_VERSION,
        'api': functions,
        'commands': _commands(),
        'blocks': _blocks(), 'kinds': list(pack_store.KINDS), 'depends': _depends(),
        'stages': [dict(id=i, label=l, kind=STAGE_KIND) for i, l in StatusFile.STAGES],
        'requires': {'profile_fields': ['interface', 'out_dir', 'technology | native'],
                     'native_fields': ['workspace', 'library', 'cds_lib?', 'create_library?', 'tech_library?', 'account?']},
        'capabilities': {'passive_top_build': True, 'passive_top_emx': True, 'em_status': True, 'profile': True,
                         'profile_formats': ['json'] + (['yaml'] if _has_yaml() else []), 'status_json': True,
                         'command_wrapper': True, 'geometry_only': True, 'quick_emx': True, 'process_file': True},
        'command_wrapper': dict(
            edautil.command_wrapper.describe(command_hook.RESOURCES), flag='--command-wrapper',
            profile_field='command_wrapper', precedence=['--command-wrapper', 'VCO_COMMAND_WRAPPER', 'profile command_wrapper'], format='shell-style string or JSON array; prefix argv verbatim before the command',
            example=edition_data.get('command_wrapper_example') or 'lock-tool run eda:{resource} --',
            not_wrapped=['emx --version / --license probes', 'tool-path hints', 'version stage']),
        'status': {'file': 'status.json', 'schema': STATUS_SCHEMA, 'heartbeat_seconds': 10,
                   'cancel': 'SIGTERM or <out_dir>/control/cancel'},
        'exit_codes': {'0': 'done', '1': 'failed (design, assembly, EMX or checks)', '2': 'input or dependency problem',
                       '3': 'cancelled'},
    }


def _has_yaml():
    try:
        import yaml  # noqa: F401
        return True
    except ImportError:
        return False
