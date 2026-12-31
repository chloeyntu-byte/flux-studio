"""Task-local OA writer. Only creates a previously absent design cell.

The preview geometry is the write contract; native standard vias are created
from the attached technology, never by drawing cut-looking rectangles.
"""
import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import signal
import stat
import shutil
import subprocess
import time
import uuid

import jobfiles
import runtime_config
from _vendor.vco_shared.edautil import nograph_display

ROOT = Path(__file__).resolve().parent
VIRTUOSO = None
ENV_FILE = None
RUNTIME_ENV = {}
RUNTIME_SNAPSHOT = None


def configure_runtime(values=None):
    """Restore the invoking editor's whitelisted environment only to OA children."""
    RUNTIME_ENV.clear()
    for key, value in (values or {}).items():
        if key in runtime_config.ENVIRONMENT_KEYS and ((isinstance(value, str) and '\x00' not in value) or (key in runtime_config.NATIVE_ISOLATION_KEYS and value is None)):
            RUNTIME_ENV[key] = value
OWNER = pwd.getpwuid(os.getuid() if os.geteuid() != 0 else ROOT.stat().st_uid).pw_name


def configure_context(context=None, workspace=None, cds_lib=None):
    global VIRTUOSO, ENV_FILE, OWNER, RUNTIME_SNAPSHOT
    if context is None and RUNTIME_SNAPSHOT:
        context = {'source_process': {'uid': pwd.getpwnam(RUNTIME_SNAPSHOT['user']).pw_uid,
            'executable': RUNTIME_SNAPSHOT['virtuoso'], 'workspace': RUNTIME_SNAPSHOT['workspace'],
            'environment': RUNTIME_SNAPSHOT['environment'], 'pid': RUNTIME_SNAPSHOT.get('source_pid')},
            'environment': RUNTIME_SNAPSHOT['environment']}
    snapshot = runtime_config.discover_runtime(context, workspace, cds_lib)
    VIRTUOSO, ENV_FILE, OWNER = snapshot['virtuoso'], snapshot['env_file'], snapshot['user']
    RUNTIME_ENV.clear()
    RUNTIME_ENV.update(snapshot['environment'])
    RUNTIME_SNAPSHOT = snapshot
    return snapshot


def ensure_runtime(workspace=None, cds_lib=None):
    return RUNTIME_SNAPSHOT or configure_context(workspace=workspace, cds_lib=cds_lib)
NAME = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,79}$')


def failure_detail(output, returncode, errors):
    """Message part after 'Cadence operation failed: ' (never empty).

    The *Error* lines when there are any; otherwise (e.g. the batch crashed while exiting, X IO error)
    the exit status and the last non-empty lines of its stdout/stderr.
    """
    # the first error is the cause; what follows is mostly its consequence
    detail = '; '.join(errors if len(errors) <= 6 else errors[:1] + errors[-5:])
    if not detail:
        tail = [line.strip() for line in (output or '').splitlines() if line.strip()][-6:]
        detail = 'exit status %s; last output: %s' % (returncode, ' | '.join(tail) or '(none)')
    detail = detail[:1200]
    hint = runtime_config.license_hint(detail + '\n' + (output or '')[-4000:])
    return detail + ' ' + hint if hint else detail


KNOWN_STARTUP_ERROR = '*Error* The default SKILL generic function has not been defined for the function "asiEnvGetVar". Ensure that this function is called with the correct argument(s) (tool partition name).'


def _error_lines(output):
    """(error lines, those without the known simulator-registration one) of a batch log."""
    lines = [line for line in output.splitlines() if '*Error*' in line or 'SYNTAX ERROR' in line]
    return lines, [line for line in lines if line.strip() != KNOWN_STARTUP_ERROR]


def timeout_detail(output, timeout):
    """Message of a batch stopped at its time limit: the first error in its log, if any, and the last lines."""
    errors = _error_lines(output)[1]
    return 'Cadence batch timed out after %g s. %sLast output: %s' % (
        timeout, 'First error: %s ' % errors[0].strip()[:600] if errors else '', last_lines(output))


def last_lines(output, count=5):
    lines = [line.strip() for line in output.splitlines() if line.strip()][-count:]
    return (' | '.join(lines) or '(none)')[-1000:]


def _group_alive(group):
    try:
        os.killpg(group, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _stop_group(proc, grace=5):
    """End the batch and everything in its own session.  The leader (runuser, a command wrapper) can end at SIGTERM
    while Virtuoso, or the process it leaves behind while handling the signal, stays: the group decides, not the leader."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, number)
        except (ProcessLookupError, PermissionError):
            pass
        end = time.monotonic() + grace
        while time.monotonic() < end:
            if proc.poll() is not None and not _group_alive(proc.pid):
                return
            time.sleep(.05)


def skill(value):
    if value is None:
        return 'nil'
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=True)
    if isinstance(value, bool):
        return 't' if value else 'nil'
    if isinstance(value, (int, float)):
        return format(value, '.10g')
    return 'list(' + ' '.join(skill(v) for v in value) + ')'


def _native_can_traverse(path, account):
    if os.geteuid() == account.pw_uid:
        return os.access(str(path), os.X_OK)
    # runuser lives in /usr/sbin, which a minimal PATH (env -i, cron, desktop launchers) does not carry
    runuser = shutil.which('runuser') or shutil.which('runuser', path='/usr/sbin:/sbin')
    test = shutil.which('test', path=os.defpath)
    if not runuser or not test:
        raise ValueError('Native directory validation requires runuser and test.')
    return subprocess.run([runuser, '-u', account.pw_name, '--', test, '-x', str(path)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          env={'PATH': os.defpath, 'LANG': 'C', 'LC_ALL': 'C'},
                          timeout=10).returncode == 0


def _require_native_traversal(path, account):
    if _native_can_traverse(path, account):
        return
    for component in reversed((path,) + tuple(path.parents)):
        if not _native_can_traverse(component, account):
            info = component.stat()
            raise ValueError('Native user {} cannot traverse existing directory {} (uid={}, mode={:04o}); '
                             'existing permissions were unchanged.'.format(account.pw_name, component,
                                 info.st_uid, stat.S_IMODE(info.st_mode)))
    raise ValueError('Native user {} cannot traverse {}.'.format(account.pw_name, path))


def workspace_runtime_root(workspace):
    """``<workspace>/flux_runtime``: where every Flux version keeps run products (never the installation)."""
    return Path(workspace) / runtime_config.RUNTIME_FOLDER


def _cross_privilege(account):
    """root runs the tools as another account (a run_user that is not root)."""
    return os.geteuid() == 0 and account.pw_uid != 0


STATE_ROOT = Path('/var/lib')           # root's state directory: <STATE_ROOT>/flux/jobs (tests replace it)


def _job_candidates(runtime, account):
    """[(label, start directory, [(name, mode, owner), ...], trusted_start)] in the order they are tried.

    Flux running as the design user itself: ``<workspace>/flux_runtime/jobs``, both levels the user's.
    root running the tools as another account (cross privilege): never inside the workspace, which that account can
    rewrite.  In this order: the installation's own ``runtime``; ``$TFGEN_JOB_ROOT/<h>``; ``/var/lib/flux/jobs/<h>``
    (``<h>`` = sha256(workspace)[:16]).  Every level is root's, exactly 0755, and the start directory must be root's
    down from ``/`` (opened and checked level by level: runtime_config.open_trusted_dir); only the single job
    directory is handed to the account.  root's home is no place for it: the account cannot enter it."""
    workspace = (runtime or {}).get('workspace')
    if account is not None and _cross_privilege(account):
        import hashlib
        digest = hashlib.sha256(str(Path(workspace or '/').resolve()).encode()).hexdigest()[:16]
        found = [('installation runtime', ROOT, [('runtime', 0o755, 'root')], True)]
        override = os.environ.get('TFGEN_JOB_ROOT')
        if override is not None:                  # set at all counts; an empty value is skipped, never taken as '.'
            found.append(('TFGEN_JOB_ROOT', Path(os.path.expanduser(override)) if override else None,
                          [(digest, 0o755, 'root')], True))
        found.append(('state directory', STATE_ROOT, [('flux', 0o755, 'root'), ('jobs', 0o755, 'root'),
                                                      (digest, 0o755, 'root')], True))
        return found
    if not workspace:
        return [('installation runtime', ROOT, [('runtime', 0o700, 'account')], False)]
    return [('workspace', Path(workspace), [(runtime_config.RUNTIME_FOLDER, 0o755, 'account'), ('jobs', 0o700, 'account')], False)]


def _open_level(parent_fd, name, mode, owner, account, flags, shown):
    """Create or open ``name`` below the already open ``parent_fd`` (never following a symlink).  A directory this
    call creates gets its mode (and, for an ``account`` level, its owner) on the opened descriptor itself.  An
    existing directory is accepted only when it belongs to the account (``account`` levels) or to root without
    group/other write permission (``root`` levels) and the account can enter it.  Returns the open descriptor."""
    try:
        os.mkdir(name, mode, dir_fd=parent_fd)
        created = True
    except FileExistsError:
        created = False
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            raise ValueError('No permission to enter the runtime directory {} as {}.'.format(shown, account.pw_name)) from exc
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ValueError('Runtime directory must be a real directory, not a symlink or file: {}.'.format(shown)) from exc
        raise ValueError('Cannot open the runtime directory {}: {}.'.format(shown, exc.strerror)) from exc
    try:
        info = os.fstat(fd)
        if created:
            os.fchmod(fd, mode)
            if owner == 'account' and os.geteuid() == 0:
                os.fchown(fd, account.pw_uid, account.pw_gid)
        else:
            mode_bits = stat.S_IMODE(info.st_mode)
            if owner == 'account':
                good = info.st_uid == account.pw_uid and mode_bits & 0o700 == 0o700
                expected = 'owned by {} (uid {}) with owner access'.format(account.pw_name, account.pw_uid)
            else:
                good = info.st_uid == 0 and mode_bits == mode
                expected = 'owned by root with mode {:04o}'.format(mode)
            if not good:
                raise ValueError('Native user {} cannot use existing directory {} (uid={}, mode={:04o}; expected {}); '
                                 'existing permissions were unchanged.'.format(account.pw_name, shown, info.st_uid,
                                                                               mode_bits, expected))
            _require_native_traversal(Path(shown), account)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _job_location(directory):
    """The job directory's own record of where it was placed and which candidates were skipped (None if absent)."""
    try:
        return json.loads(jobfiles.read_text(directory, 'job-location.json'))
    except (jobfiles.JobFileError, ValueError):
        return None


def _open_candidate(label, start, levels, trusted, account, flags):
    """Open the start directory (a trusted one component by component from /) and every level below it by
    descriptor.  Returns (descriptors, shown path); closes what it opened on failure."""
    if start is None:
        raise ValueError('{} is set but empty (empty override)'.format(label))
    if trusted:
        first = runtime_config.open_trusted_dir(start, label)
    else:
        first = os.open(str(Path(start).resolve(strict=True)), flags)
    opened, shown = [first], Path(os.path.realpath(str(start)))
    try:
        _require_native_traversal(shown, account)
        import fcntl
        # first creation by two jobs at once: one at a time per start directory, so no job sees a half-made level
        fcntl.flock(first, fcntl.LOCK_EX)
        for name, mode, owner in levels:
            shown = shown / name
            try:
                opened.append(_open_level(opened[-1], name, mode, owner, account, flags, shown))
            except OSError as exc:
                raise ValueError('cannot create {} as root: {}'.format(shown, exc.strerror)) from exc
        fcntl.flock(first, fcntl.LOCK_UN)
        return opened, shown
    except BaseException:
        for fd in opened:
            os.close(fd)
        raise


def job_dir(label, runtime=None):
    """A new native job directory handed to the account that runs the tools.  The candidates (_job_candidates) are
    tried in order; one that cannot be used (missing, not root's down from /, the account cannot enter it, a symlink
    or a level of the wrong owner/mode) is skipped, and every skipped candidate with its reason is written into the
    job directory as ``job-location.json`` (and returned in the result of write_cell)."""
    if runtime is None:
        ensure_runtime()
    if not isinstance(label, str) or not re.fullmatch(r'[A-Za-z0-9_]+', label):
        raise ValueError('Invalid native job label.')
    snapshot = runtime if runtime is not None else RUNTIME_SNAPSHOT
    account = pwd.getpwnam(runtime['user'] if runtime is not None else OWNER)
    if os.geteuid() not in (0, account.pw_uid):
        raise ValueError('Native job must belong to the actual design user.')
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0)
    skipped = []
    for where, start, levels, trusted in _job_candidates(snapshot, account):
        try:
            opened, shown = _open_candidate(where, start, levels, trusted, account, flags)
        except (ValueError, OSError) as exc:
            skipped.append({'candidate': where, 'path': str(start or ''), 'reason': str(exc)})
            continue
        name = None
        try:
            # Making the job directory, handing it over and writing its location record can fail too (no space,
            # a quota): that candidate is skipped like any other and the next one tried.
            name = datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '_' + label + '_' + uuid.uuid4().hex[:8]
            os.mkdir(name, 0o700, dir_fd=opened[-1])
            child_fd = os.open(name, flags, dir_fd=opened[-1])
            try:
                os.fchmod(child_fd, 0o700)
                if os.geteuid() == 0:
                    os.fchown(child_fd, account.pw_uid, account.pw_gid)
            finally:
                os.close(child_fd)
            directory = shown / name
            jobfiles.write_new(directory, 'job-location.json', json.dumps(
                {'used': where, 'path': str(shown), 'skipped': skipped}, indent=2) + '\n', 0o644)
            return directory
        except (ValueError, OSError) as exc:
            skipped.append({'candidate': where, 'path': str(start or ''),
                            'reason': 'making the job directory failed: {}'.format(exc)})
            if name is not None:
                for leftover in ('job-location.json', None):       # best effort: do not leave a half-made job behind
                    try:
                        if leftover:
                            fd = os.open(name, flags, dir_fd=opened[-1])
                            try:
                                os.unlink(leftover, dir_fd=fd)
                            finally:
                                os.close(fd)
                        else:
                            os.rmdir(name, dir_fd=opened[-1])
                    except OSError:
                        pass
        finally:
            for fd in opened:
                os.close(fd)
    raise ValueError('No usable place for the native job directory: ' + '; '.join(
        '{} ({}): {}'.format(item['candidate'], item['path'], item['reason']) for item in skipped))


def _read_fd(fd):
    """Everything written so far to the file behind ``fd`` (opened read-write by jobfiles.create)."""
    chunks, offset = [], 0
    while True:
        chunk = os.pread(fd, 1 << 20, offset)
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
    return b''.join(chunks).decode('utf-8', 'replace')


def run_skill(source, workspace, directory, timeout=120, cds_lib=None, runtime=None):
    # One snapshot decides the account, the installation, the environment and the workspace of this run: the one
    # given, or (entry point without one) the live one read here, once.
    snapshot = runtime if runtime is not None else ensure_runtime(workspace, cds_lib)
    native_env = snapshot.get('environment', {})
    executable = snapshot['virtuoso']
    env_file = snapshot.get('env_file')
    owner = snapshot['user']
    if Path(workspace).resolve() != Path(snapshot['workspace']).resolve():
        raise ValueError('The frozen native runtime belongs to a different workspace.')
    if cds_lib is not None and runtime_config.resolve_mapping(workspace, cds_lib) != Path(snapshot['cds_lib']).resolve():
        raise ValueError('The frozen native runtime belongs to a different library mapping.')
    if cds_lib is not None:
        mapping = runtime_config.resolve_mapping(workspace, cds_lib)
        if not mapping.is_file():
            raise ValueError('The invoking library mapping file does not exist.')
        source = 'ddSetForcedLib(%s)\nddUpdateLibList()\n' % skill(str(mapping)) + source
    source_path = directory / 'job.il'
    jobfiles.write_new(directory, 'job.il', source, 0o644)          # exclusive, never through a planted link
    # An error outside the job's own errset would leave Virtuoso waiting at its prompt until the time limit.
    driver_path = directory / 'run.il'
    jobfiles.write_new(directory, 'run.il', 'if(errset(load(%s) t) then exit(0) else exit(1))\n' % skill(str(source_path)), 0o644)
    # No inherited MPS session and no global environment modifications.
    child_env = runtime_config.native_environment(dict(os.environ), native_env)
    for key in tuple(child_env):
        if key.startswith('CDS_MPS_'):
            del child_env[key]
    child_env['LANG'] = 'en_US.UTF-8'
    child_env['LC_ALL'] = 'en_US.UTF-8'
    import command_hook
    command_hook.mark_environment(child_env, 'virtuoso')
    # Started by this process, before the account change: an own display, not the one all -nograph runs of the account share.
    child_env = nograph_display.environment(child_env)
    wrapper = (command_hook.CHILD_SHELL +
               'TFGEN_CDS_SET="${CDS_LIC_FILE+x}"; TFGEN_CDS_LICENSE="${CDS_LIC_FILE-}"; '
               'TFGEN_LM_SET="${LM_LICENSE_FILE+x}"; TFGEN_LM_LICENSE="${LM_LICENSE_FILE-}"; '
               'if [ -n "$1" ]; then source "$1" || exit $?; fi; '
               'if [ -n "$6" ]; then export PATH="$6${PATH:+:$PATH}"; fi; '
               'if [ "$TFGEN_CDS_SET" = x ]; then export CDS_LIC_FILE="$TFGEN_CDS_LICENSE"; fi; '
               'if [ "$TFGEN_LM_SET" = x ]; then export LM_LICENSE_FILE="$TFGEN_LM_LICENSE"; fi; '
               # The launcher runs with umask 077 (private logs); Virtuoso would then create cell directories 0700 /
               # files 0600 that the design user cannot read.  The job directory itself is made 0700 by jobfiles, not by this umask.
               'umask 022; '
               'cd "$2" || exit 1; exec "$3" -ocean -nograph -nocdsinit -restore "$4" -log "$5"')
    args = ['/bin/bash', '-c', wrapper,
            'transformer-generator', env_file or '', str(snapshot['workspace']), executable, str(driver_path), str(directory / 'ocean.log'), ':'.join(snapshot['helper_dirs'])]
    if os.geteuid() == 0:
        runuser = shutil.which('runuser')
        if not runuser:
            raise RuntimeError('Root automation requires the existing runuser system utility. Launch Flux as the design user.')
        args = [runuser, '-u', owner, '--'] + args
    args = command_hook.wrap_argv(args, 'virtuoso')    # command wrapper (no-op when none is set)
    child_env = command_hook.wrap_environment(child_env, 'virtuoso')
    # The log is opened (exclusively, no symlink) before the process starts and the same descriptor is the child's
    # stdout/stderr and our reader afterwards: nothing is written to this file by path.
    log_fd = jobfiles.create(directory, 'stdout.log', 0o644, read=True)
    try:
        proc = subprocess.Popen(args, env=child_env, stdout=log_fd, stderr=subprocess.STDOUT, start_new_session=True)
        clock = command_hook.StartClock('virtuoso', log_fd)
        try:
            while True:
                try:
                    proc.wait(timeout=.1)
                    break
                except subprocess.TimeoutExpired:
                    stopped = clock.expired(timeout)
                    command_hook.holding('virtuoso', clock)
                    if stopped:
                        output = _read_fd(log_fd)               # before the kill adds its own lines
                        break
        except BaseException:                   # cancelled (Ctrl-C, SIGTERM of a flow), also while a lock is awaited
            _stop_group(proc)
            raise
        if proc.returncode is None:
            _stop_group(proc)
            if stopped == 'wrapper_timed_out':
                raise clock.queue_error()
            raise RuntimeError('%s. See %s.' % (timeout_detail(output, timeout), directory / 'stdout.log'))
        output = _read_fd(log_fd)
    finally:
        command_hook.WAITING.pop('virtuoso', None)
        os.close(log_fd)
    command_hook.check_started('virtuoso', proc.returncode, output)
    error_lines, unexpected_errors = _error_lines(output)
    # A legacy PDK libInit emits this single known simulator-registration
    # error before any job script. A completed job must still prove its own marker.
    completed = 'TFGEN_SUCCESS' in output or 'TFGEN_PDK_SUCCESS' in output
    if proc.returncode != 0 or unexpected_errors or (error_lines and not completed):
        raise RuntimeError('Cadence operation failed: ' + failure_detail(output, proc.returncode,
                                                                         unexpected_errors or error_lines))
    return output


def expected_library_string(library_path, technology, runtime):
    """The library path a SKILL ``readPath`` comparison uses.  root runs the tools: the resolved, checked path
    ``permitted_library`` returned is what is handed to them (and compared); otherwise the mapped path as given."""
    if runtime_config._is_root_account(runtime.get('user')):
        return str(library_path)
    return str(technology['library_path'])


def write_cell(library, cell, workspace, technology, result, design, runtime=None, allow_existing_cell=False):
    if not NAME.fullmatch(library) or not NAME.fullmatch(cell):
        raise ValueError('Library and cell names must start with a letter and contain only letters, digits and underscores (up to 80 characters).')
    if runtime is None:
        runtime = ensure_runtime(workspace, technology.get('cds_lib'))     # the one read of the live runtime; all else uses it
    library_path = runtime_config.permitted_library(Path(technology['library_path']).resolve(), workspace, technology,
                                                    technology.get('_permission_context'), runtime=runtime)
    expected_library_path = expected_library_string(library_path, technology, runtime)
    geometry = result['geometry']
    for port in geometry['ports']:
        if port.get('access_direction', 'bottom') not in ('bottom', 'top', 'left', 'right', 'internal'):
            raise ValueError('A native pin requires one supported physical access direction.')
    directory = job_dir('generate', runtime=runtime)
    jobfiles.write_new(directory, 'design.json', json.dumps(design, ensure_ascii=False, indent=2), 0o644)
    jobfiles.write_new(directory, 'geometry.json', json.dumps(result, ensure_ascii=False, indent=2), 0o644)
    digest = hashlib.sha256(json.dumps(geometry, sort_keys=True).encode()).hexdigest()
    # The layout is written into a private, uniquely named staging cell of the same library and only
    # moved to the target after its own dbSave: ccpRename (no overwrite) for a new cell, dbCopyCellView
    # (no overwrite) into an existing cell (allow_existing_cell).  Both refuse when the target appeared
    # meanwhile, so a layout or cell another session saved under the target name is never reopened,
    # overwritten or deleted.  A failed write deletes the staging cell only; the target name is never
    # touched by the cleanup.
    stage = '%s__tfgen_%s' % (cell[:56], uuid.uuid4().hex[:12])
    L, C, T = skill(library), skill(cell), skill(stage)
    stage_spec = 'gdmCreateSpec(%s %s nil nil "CDBA")' % (L, T)
    lines = [
        'tfgenStaged=nil tfgenCommitted=nil',
        'procedure(tfgenCleanup() let((obj)',
        ' foreach(c dbGetOpenCellViews() when(c~>libName==%s && c~>cellName==%s dbPurge(c)))' % (L, T),
        ' when(tfgenStaged && !tfgenCommitted obj=ddGetObj(%s %s) when(obj ddDeleteObj(obj)) printf("TFGEN_CLEANUP\\n"))' % (L, T),
        '))',
        'procedure(tfgenWrite() let((lib tf cv s n group v vd pin term groups out)',
        'lib=ddGetObj(%s)' % L,
        'unless(lib error("TFGEN missing library"))',
        'unless(lib~>readPath==%s error("TFGEN library binding changed; reload the library"))' % skill(expected_library_path),
        ('when(ddGetObj(%s %s "layout") error("TFGEN target layout view already exists"))' % (L, C) if allow_existing_cell else
         'when(ddGetObj(%s %s) error("TFGEN target cell already exists; choose a new name"))' % (L, C)),
        'when(ddGetObj(%s %s) error("TFGEN staging cell already exists"))' % (L, T),
        'tf=techGetTechFile(lib)',
        'unless(tf && tf~>libName==%s error("TFGEN attached technology changed"))' % skill(technology['technology']),
        'when(lib~>name==tf~>libName error("TFGEN refuses a technology library"))',
        'unless(tf~>path==%s error("TFGEN technology-file binding changed"))' % skill(technology['technology_path']),
        'tfgenStaged=t',
        'cv=dbOpenCellViewByType(%s %s "layout" "maskLayout" "w")' % (L, T),
        'unless(cv error("TFGEN cannot create layout"))',
        'groups=makeTable("tfgenGroups" nil)',
    ]
    def group_part(part):
        return 'pgs' if part in ('pgs', 'ground_route') else ('ring' if part == 'ring' else 'body')
    parts = sorted(set(group_part(p['part']) for p in geometry['polygons']) |
                   set(group_part(v.get('part', 'body')) for v in geometry['vias']) |
                   set(group_part(p.get('part', 'body')) for p in geometry['ports']))
    for part in parts:
        lines.append('groups[%s]=dbCreateFigGroup(cv %s t list(0 0) "R0")' % (skill(part), skill('TFGEN_' + part.upper())))
    for net in sorted(set(p.get('net', 'GND') for p in geometry['polygons'])):
        lines.append('dbMakeNet(cv %s)' % skill(net))
    for poly in geometry['polygons']:
        lines += ['s=dbCreatePolygon(cv list(%s "drawing") %s)' % (skill(poly['layer']), skill(poly['points'])),
                  'unless(s error("TFGEN polygon creation failed"))',
                  's~>net=dbFindNetByName(cv %s)' % skill(poly.get('net', 'GND')),
                  'dbAddFigToFigGroup(groups[%s] s)' % skill(group_part(poly['part']))]
    for via in geometry['vias']:
        params = [['cutRows', via['rows']], ['cutColumns', via['columns']], ['cutSpacing', via['cut_spacing']]]
        # Large-array spacing can differ from the single-cut viaDef default.
        lines += ['vd=techFindViaDefByName(tf %s)' % skill(via['via_def']),
                  'unless(vd error("TFGEN missing actual via definition"))',
                  'v=dbCreateVia(cv vd %s "R0" %s)' % (skill(via['origin']), skill(params)),
                  'unless(v error("TFGEN native via creation failed"))',
                  'v~>net=dbFindNetByName(cv %s)' % skill(via.get('net', 'P')),
                  'dbAddFigToFigGroup(groups[%s] v)' % skill(group_part(via.get('part', 'body')))]
    # OA pin names are unique in a cellview.  The first pin of a terminal is named after it; further pins of
    # the same terminal (lateral TAPs: one pin at each end) are created with a nil name so OA assigns a
    # unique one.  The terminal and net keep the name, which is what LVS, the readback and EMX use; a
    # made-up name such as CTAP__2 could collide with a user's own pin or label names.
    named_pins = set()
    for port in geometry['ports']:
        pin_name = None if port['name'] in named_pins else port['name']
        named_pins.add(port['name'])
        lines += ['n=dbMakeNet(cv %s)' % skill(port['net']),
                  'term=or(dbFindTermByName(cv %s) dbCreateTerm(n %s "inputOutput"))' % (skill(port['name']), skill(port['name'])),
                  's=dbCreateRect(cv list(%s "drawing") %s)' % (skill(port['layer']), skill(port['bbox'])),
                  's~>net=n',
                  'pin=dbCreatePin(n s %s term)' % ('nil' if pin_name is None else skill(pin_name)),
                  'unless(pin error("TFGEN pin binding failed"))',
                  # An unrouted TAP pin (tap_lead none) sits inside the coil: reachable from every side.
                  ('pin~>accessDir=list("top" "bottom" "left" "right")' if port.get('access_direction') == 'internal'
                   else 'pin~>accessDir=list(%s)' % skill(port.get('access_direction', 'bottom'))),
                  'dbAddFigToFigGroup(groups[%s] s)' % skill(group_part(port.get('part', 'body')))]
    lines += [
        'dbReplaceProp(cv "tfgenVersion" "string" "2.4.0")',
        'dbReplaceProp(cv "tfgenGeometryHash" "string" %s)' % skill(digest),
        'dbReplaceProp(cv "tfgenParameters" "string" %s)' % skill(json.dumps(design, ensure_ascii=True, sort_keys=True)),
        'dbReplaceProp(cv "tfgenPortContract" "string" %s)' % skill(json.dumps(geometry['ports'], ensure_ascii=True, sort_keys=True)),
        'unless(dbSave(cv) error("TFGEN save failed"))',
        'dbClose(cv)',
    ]
    if allow_existing_cell:
        lines += [
            'cv=dbOpenCellViewByType(%s %s "layout" "" "r")' % (L, T),
            'unless(cv error("TFGEN staging readback failed"))',
            'unless(dbCopyCellView(cv %s %s "layout" nil nil) error("TFGEN target layout view appeared meanwhile; '
            'nothing was overwritten"))' % (L, C),
            'dbClose(cv)',
            'tfgenCommitted=t',
            # The staging cell (ours, unique name) is no longer needed; never the target.
            'let((o) o=ddGetObj(%s %s) when(o ddDeleteObj(o)))' % (L, T),
        ]
    else:
        lines += [
            'unless(car(errset(ccpRename(%s gdmCreateSpec(%s %s nil nil "CDBA") nil) t)) '
            'error("TFGEN target cell appeared meanwhile; nothing was overwritten"))' % (stage_spec, L, C),
            'tfgenCommitted=t',
        ]
    lines += [
        'cv=dbOpenCellViewByType(%s %s "layout" "" "r")' % (L, C),
        'unless(cv error("TFGEN readback failed"))',
        'unless(dbGetPropByName(cv "tfgenGeometryHash") && dbGetPropByName(cv "tfgenGeometryHash")~>value==%s '
        'error("TFGEN target layout is not the one written"))' % skill(digest),
        'out=outfile(%s)' % skill(str(directory / 'readback.tsv')),
        'fprintf(out "CELL\\t%s\\t%s\\t%s\\t%L\\n" cv~>libName cv~>cellName tf~>libName cv~>bBox)',
        'fprintf(out "COUNTS\\t%d\\t%d\\t%d\\t%d\\n" length(cv~>shapes) length(cv~>vias) length(cv~>terminals) length(cv~>figGroups))',
        'foreach(s cv~>shapes fprintf(out "POLYGON\\t%L\\t%L\\t%L\\t%L\\t%L\\n" s~>objType s~>lpp s~>points s~>bBox s~>net~>name))',
        # The last column numbers the via instance on its VIA row and on each of its VIAFIG rows, so two
        # arrays of one definition at one origin are verified separately (evidence.verify_readback).
        'let((i) i=0 foreach(v cv~>vias i=i+1 fprintf(out "VIA\\t%L\\t%L\\t%L\\t%L\\t%L\\t%d\\n" v~>viaHeader~>viaDefName v~>origin v~>bBox v~>viaHeader~>overrideParams v~>net~>name i) foreach(s v~>viaHeader~>master~>shapes fprintf(out "VIAFIG\\t%L\\t%L\\t%L\\t%L\\t%d\\n" v~>origin v~>viaHeader~>viaDefName s~>layerName s~>bBox i))))',
        'foreach(term cv~>terminals fprintf(out "PORT\\t%s\\t%L\\t%L\\t%L\\n" term~>name term~>net~>name term~>pins~>fig~>bBox term~>pins~>fig~>lpp))',
        # One row per pin with its own rectangle and layer, so pins of one terminal (lateral TAPs) are
        # matched individually (rectangle + layer + access direction).
        'foreach(term cv~>terminals foreach(pin term~>pins fprintf(out "PINACCESS\\t%s\\t%L\\t%L\\t%L\\t%L\\n" term~>name pin~>accessDir term~>direction pin~>fig~>bBox pin~>fig~>lpp)))',
        'foreach(group cv~>figGroups fprintf(out "GROUP\\t%s\\t%d\\n" group~>name length(group~>figs)))',
        'close(out)',
        'dbClose(cv)',
        'printf("TFGEN_SUCCESS\\n")',
        't))',
        'if(errset(tfgenWrite() t) then exit(0) else progn(errset(tfgenCleanup() t) exit(1)))',
    ]
    output = run_skill('\n'.join(lines) + '\n', workspace, directory, cds_lib=technology.get('cds_lib'), runtime=runtime)
    if 'TFGEN_SUCCESS' not in output:
        raise RuntimeError('Cadence did not return the success marker. See the task logs.')
    readback = jobfiles.read_text(directory, 'readback.tsv')
    counts_line = next(line for line in readback.splitlines() if line.startswith('COUNTS\t'))
    shapes, vias, ports, groups = map(int, counts_line.split('\t')[1:])
    if shapes != len(geometry['polygons']) + len(geometry['ports']) or vias != len(geometry['vias']) or ports != len({p['name'] for p in geometry['ports']}) or groups != len(parts):
        raise RuntimeError('Saved OA shape/via/port/group counts do not match. Results are retained for inspection.')
    from evidence import verify_readback
    from technology import drawing_grid
    actual = verify_readback(readback, geometry, drawing_grid(technology))
    report = {'ok': True, 'library': library, 'cell': cell, 'view': 'layout', 'technology': technology['technology'],
              'counts': {'shapes': shapes, 'vias': vias, 'ports': ports, 'groups': groups},
              'geometry_hash': digest, 'report': str(directory / 'readback.tsv'), 'run_dir': str(directory),
              'warnings': result.get('warnings', []), 'oa_verification': actual,
              'job_location': _job_location(directory),
              'verification': 'OA reopened and geometry/native cuts checked; no foundry DRC signoff'}
    jobfiles.write_new(directory, 'result.json', json.dumps(report, ensure_ascii=False, indent=2), 0o644)
    return report


def list_libraries(workspace, cds_lib=None, runtime=None):
    """Read the actual native mapping, including includes and relative defines.  ``runtime``: the snapshot the caller
    already discovered (no second discovery)."""
    snapshot = runtime if runtime is not None else configure_context(workspace=workspace, cds_lib=cds_lib)
    directory = job_dir('library_catalog', runtime=snapshot)
    records = directory / 'libraries.tsv'
    source = '''
let((f lib tf captured)
 f=outfile(%s)
 unless(f error("TFGEN cannot write the library catalog"))
 foreach(lib ddGetLibList()
  captured=errset(techGetTechFile(lib) nil)
  tf=if(captured then car(captured) else nil)
  fprintf(f "LIB\\t%%L\\t%%L\\t%%L\\t%%L\\n" lib~>name lib~>readPath if(tf then tf~>libName else nil) if(tf then tf~>path else nil))
 )
 close(f)
 printf("TFGEN_PDK_SUCCESS\\n")
)
exit(0)
''' % skill(str(records))
    run_skill(source, workspace, directory, cds_lib=cds_lib, runtime=snapshot)
    from technology import parse_skill
    entries = []
    for line in jobfiles.read_text(directory, 'libraries.tsv').splitlines():
        parts = line.split('\t')
        if len(parts) != 5 or parts[0] != 'LIB':
            raise ValueError('The native library catalog is malformed.')
        name, path, tech_name, tech_path = [parse_skill(value) for value in parts[1:]]
        entries.append(dict(name=name, library_path=path, technology=tech_name,
            technology_path=tech_path, is_technology=not tech_name or name == tech_name))
    return entries
