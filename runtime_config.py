"""Portable runtime discovery and exact design-library authorization.

Only existing installations are used. Runtime values are private process data;
public diagnostics never include license values or loader environment contents.
"""
import os
from pathlib import Path
import pwd
import re
import shutil
import stat

import site_detect

ROOT = Path(__file__).resolve().parent
LAST_RUNTIME = None      # the most recent discovery, for diagnostics only: authorization uses the snapshot that runs the job
NATIVE_ISOLATION_KEYS = ('LD_LIBRARY_PATH', 'LD_PRELOAD', 'PYTHONHOME',
    'PYTHONPATH', 'TCL_LIBRARY', 'TK_LIBRARY', 'QT_PLUGIN_PATH')
RUNTIME_FOLDER = 'flux_runtime'         # <workspace>/flux_runtime: run products of every Flux version and copy
NO_WORKSPACE = 'Cannot locate a workspace with cds.lib.'      # the UI starts empty on these two, they are no failure
NO_LIBRARIES = 'No design library with a technology is in {}.'
ENVIRONMENT_KEYS = frozenset(('PATH', 'CDS_LIC_FILE', 'LM_LICENSE_FILE',
    'CDSHOME', 'IC_HOME', 'CDS_ROOT', 'CDS_INST_DIR', 'OA_HOME',
    'CDS_AUTO_64BIT') + NATIVE_ISOLATION_KEYS)


def _captured_environment(values):
    """Retain private whitelisted states; None differs from a present empty value."""
    if not isinstance(values, dict):
        raise ValueError('The captured native environment must be a dictionary.')
    result = {}
    for key, value in values.items():
        if key not in ENVIRONMENT_KEYS:
            continue
        if value is not None and (not isinstance(value, str) or '\x00' in value
                                  or len(value) > 65536):
            raise ValueError('Invalid captured native environment field: %s.' % key)
        result[key] = value
    return result


def original_python_environment(environment):
    """Decode the launcher's first-clean snapshot without inspecting GUI overrides."""
    if environment.get('TFGEN_ORIGINAL_PYTHON_ENV_READY') != '1':
        return None
    result = {}
    for key in NATIVE_ISOLATION_KEYS:
        marker = 'TFGEN_ORIGINAL_' + key
        state = environment.get(marker + '_SET')
        if state == '0':
            result[key] = None
        elif state == '1' and marker in environment:
            result[key] = environment[marker]
        else:
            raise ValueError('Incomplete original native environment state: %s.' % key)
    return _captured_environment(result)


def native_environment(base_environment, captured_environment):
    """Build one OA child's environment, removing GUI values before restoration."""
    result = dict(base_environment)
    for key in NATIVE_ISOLATION_KEYS:
        result.pop(key, None)
    for key, value in _captured_environment(captured_environment).items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = value
    return result


def caller_environment(environ=None):
    """The environment Flux was called with: ``environ`` with the values the launcher replaced for the GUI's own
    interpreter (LD_LIBRARY_PATH, PYTHONHOME, ...) put back."""
    environ = os.environ if environ is None else environ
    result = dict(environ)
    original = original_python_environment(environ)
    if original is None and 'TFGEN_CAPTURED_LD_LIBRARY_PATH' in environ:
        original = {'LD_LIBRARY_PATH': environ['TFGEN_CAPTURED_LD_LIBRARY_PATH'] or None}
    for key, value in (original or {}).items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = value
    return result


def _within(path, parent):
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _process(pid):
    try:
        folder = Path('/proc') / str(int(pid))
        status = folder.joinpath('status').read_text()
        uid = int(next(line for line in status.splitlines() if line.startswith('Uid:')).split()[1])
        if os.geteuid() != 0 and uid != os.getuid():
            return None
        executable = folder.joinpath('exe').resolve(strict=True)
        if executable.name.lower() != 'virtuoso':
            return None
        args = folder.joinpath('cmdline').read_bytes().split(b'\0')
        if b'-nograph' in args or b'-ocean' in args:
            return None
        # /proc is a complete editor snapshot: absent keys are explicitly unset.
        environment = {key: None for key in NATIVE_ISOLATION_KEYS}
        for item in folder.joinpath('environ').read_bytes().split(b'\0'):
            if b'=' not in item:
                continue
            key, value = item.split(b'=', 1)
            key = key.decode('ascii', 'ignore')
            if key in ENVIRONMENT_KEYS:
                value = value.decode('utf-8', 'surrogateescape')
                if len(value) > 65536:
                    return None
                environment[key] = value
        return dict(pid=int(pid), uid=uid, executable=str(executable),
                    workspace=str(folder.joinpath('cwd').resolve(strict=True)),
                    environment=environment)
    except (OSError, ValueError, StopIteration):
        return None


def discover_source_process(workspace=None):
    """The invoking ancestor; otherwise the live editor of ``workspace``.  An editor in another workspace is never
    taken for it (None: the caller goes on with its own environment).  Without a workspace the only live editor of
    this user is taken, never another user's."""
    pid, visited = os.getppid(), set()
    while pid > 1 and pid not in visited:
        visited.add(pid)
        result = _process(pid)
        if result:
            return result
        try:
            data = (Path('/proc') / str(pid) / 'stat').read_text()
            pid = int(data[data.rfind(')') + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            break
    candidates = []
    for entry in Path('/proc').iterdir():
        if entry.name.isdigit():
            item = _process(entry.name)
            if item:
                candidates.append(item)
    if workspace:
        requested = Path(workspace).expanduser().resolve()
        matching = [c for c in candidates if Path(c['workspace']).resolve() == requested]
        if len(matching) == 1:
            return matching[0]
        if len(matching) > 1:
            signatures = {(c['executable'], c['uid']) for c in matching}
            if len(signatures) == 1:
                return matching[0]
            raise ValueError('Several Virtuoso installations use this workspace. Launch Flux from the desired layout menu or set TFGEN_VIRTUOSO.')
        return None
    own = [c for c in candidates if c['uid'] == os.getuid()]
    return own[0] if len(own) == 1 else None


def editor_workspaces():
    """Working folders of this account's open Virtuoso sessions that hold a cds.lib."""
    found = []
    for entry in Path('/proc').iterdir():
        item = _process(entry.name) if entry.name.isdigit() else None
        if item and item['uid'] == os.getuid() and item['workspace'] not in found and (Path(item['workspace']) / 'cds.lib').is_file():
            found.append(item['workspace'])
    return found


def _workspace(start):
    if not start:
        return None
    path = Path(start).expanduser().resolve()
    if path.is_file() and path.name == 'cds.lib':
        return path.parent
    if not path.is_dir():
        return None
    for folder in (path,) + tuple(path.parents):
        if (folder / 'cds.lib').is_file():
            return folder
    return None


def user_cache_dir():
    """Per-user cache folder for Flux logs: ``$XDG_CACHE_HOME/flux`` or ``~/.cache/flux`` (not the installation)."""
    base = os.environ.get('XDG_CACHE_HOME')
    if not base or not os.path.isabs(base):
        base = os.path.join(os.path.expanduser('~'), '.cache')
    return Path(base) / 'flux'


def keep_path(value):
    """Absolute path of a Cadence executable as given: ``~`` expanded, a relative path joined to the working
    directory, symlinks and ``..`` left alone (``virtuoso`` on PATH is a wrapper whose real target, cdnWrapperWithOA,
    does not start the tool; collapsing ``..`` through a symlinked directory could name another object).  The
    installation is found separately, from the real path (``install_root``)."""
    text = os.path.expanduser(str(value))
    return text if os.path.isabs(text) else os.path.join(os.getcwd(), text)


def _link_paths(executable):
    """Every path naming the executable: as given, its real path, and for each step of the symlink chain the
    intermediate path (real parent directory, file name kept) and the link's target.  A launcher reached through a
    directory symlink has only such an intermediate path inside the installation's ``tools`` tree."""
    given = Path(keep_path(executable))
    paths = []

    def add(path):
        path = Path(path)
        if path not in paths:
            paths.append(path)
    add(given)
    try:
        add(given.resolve())
    except (OSError, RuntimeError):
        pass
    current = str(given)
    for _ in range(16):
        folder = os.path.realpath(os.path.dirname(current))
        step = os.path.join(folder, os.path.basename(current))
        add(step)
        try:
            target = os.readlink(step)
        except OSError:
            break
        current = os.path.normpath(target if os.path.isabs(target) else os.path.join(folder, target))
        add(current)
    return paths


def install_roots(executable):
    """[(installation root, its tools directory)]: the union of every ``tools`` / ``tools.*`` ancestor of every path
    that names the executable (_link_paths: as given, real, each link-chain step) -- the installation is recognised
    from a launcher outside the tree, through a directory symlink or a file symlink, and when the real wrapper
    lives outside ``tools`` (IC618: share/bin/cdnWrapperWithOA)."""
    found = []
    for path in _link_paths(executable):
        for parent in path.parents:
            if (parent.name == 'tools' or parent.name.startswith('tools.')) and (parent.parent, parent) not in found:
                found.append((parent.parent, parent))
    return found


def install_root(executable):
    """The first of ``install_roots`` (None when the executable is in no ``tools`` tree)."""
    roots = install_roots(executable)
    return roots[0][0] if roots else None


def _owned_by_current_uid(*paths):
    """True when every path exists and belongs to the account Flux runs as."""
    try:
        return all(os.stat(str(p)).st_uid == os.getuid() for p in paths)
    except OSError:
        return False


def _perm_text(path):
    info = os.stat(str(path))
    return 'uid={} mode={:04o}'.format(info.st_uid, stat.S_IMODE(info.st_mode))


def _others_can_write(path, trusted_uids):
    """Description when ``path`` is writable by group/other or owned by an untrusted uid, else None."""
    try:
        info = os.stat(str(path))
    except OSError:
        return None
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o022 or info.st_uid not in trusted_uids:
        return '{} ({}; expected owner uid {} and no group/other write permission)'.format(
            path, _perm_text(path), ' or '.join(str(u) for u in sorted(trusted_uids)))
    return None


_INCLUDE = re.compile(r'^\s*(?:SOFT)?INCLUDE\s+(\S+)', re.I)
_VARIABLE = re.compile(r'\$\{(\w+)\}|\$(\w+)')


def _expand_include(text, environment):
    """``$VAR`` / ``${VAR}`` / ``~`` expanded from the runtime environment (then the process environment); None
    when a variable has no value."""
    missing = []

    def one(match):
        name = match.group(1) or match.group(2)
        value = (environment or {}).get(name)
        value = value if isinstance(value, str) else os.environ.get(name)
        if not value:
            missing.append(name)
            return ''
        return value
    result = _VARIABLE.sub(one, os.path.expanduser(text))
    return None if missing else result


def mapping_include_chain(mapping, environment=None, limit=16):
    """(files, unchecked): files reached from a cds.lib through INCLUDE / SOFTINCLUDE (variables expanded, resolved,
    existing, de-duplicated) and the include lines that could not be followed (unset variable, unreadable)."""
    seen, queue, found, unchecked = {str(mapping)}, [Path(mapping)], [], []
    while queue and len(seen) <= limit:
        current = queue.pop(0)
        try:
            lines = current.read_text(errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            match = _INCLUDE.match(line)
            if not match:
                continue
            raw = match.group(1).strip('"\'')
            expanded = _expand_include(raw, environment)
            if expanded is None:
                unchecked.append('{}: {}'.format(current, line.strip()))
                continue
            target = Path(expanded)
            target = (target if target.is_absolute() else current.parent / target)
            try:
                target = target.resolve()
            except OSError:
                unchecked.append('{}: {}'.format(current, line.strip()))
                continue
            if target.is_file() and str(target) not in seen:
                seen.add(str(target))
                found.append(target)
                queue.append(target)
    return found, unchecked


def _level_problem(info, level, path, what):
    mode = stat.S_IMODE(info.st_mode)
    sticky_dir = stat.S_ISDIR(info.st_mode) and bool(mode & stat.S_ISVTX)
    if info.st_uid != 0 or (mode & 0o022 and not sticky_dir):
        return ('{} ({}): {} is uid={} mode={:04o}; expected owner uid 0 and no group/other write permission '
                'on it and every directory above it (a sticky root-owned directory is accepted)'.format(
                    path, what, level, info.st_uid, mode))
    return None


def strict_path_problem(path, what='path'):
    """ssh StrictModes style check of ``path`` and every directory above it up to ``/``: each must belong to root
    and not be writable by group/other.  Like sshd, only root-owned objects count as safe; unlike sshd a *sticky*
    root-owned directory (``/tmp``) may be group/other-writable, since nobody else can rename or replace the
    root-owned entry below it (sshd's safe_path has no such exception).  Only the *resolved* path is examined --
    that is the path handed on to the native tools.  Returns a description of the first problem, else None."""
    base = Path(os.path.realpath(str(path)))
    for level in [base] + list(base.parents):
        try:
            info = os.stat(str(level))
        except OSError as exc:
            return '{} ({}): cannot examine {} ({})'.format(path, what, level, exc.strerror)
        problem = _level_problem(info, level, path, what)
        if problem:
            return problem
    return None


def open_trusted_dir(path, what='directory'):
    """Open ``path`` (its resolved location) component by component from ``/`` with ``O_NOFOLLOW``, checking every
    level on the opened descriptor like strict_path_problem, and return the descriptor of the last one: what is
    checked is exactly what is opened (ValueError naming the level that fails)."""
    real = Path(os.path.realpath(str(path)))
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open('/', flags)
    try:
        level = Path('/')
        problem = _level_problem(os.fstat(fd), level, path, what)
        if problem:
            raise ValueError(problem)
        for part in real.parts[1:]:
            level = level / part
            try:
                child = os.open(part, flags, dir_fd=fd)
            except OSError as exc:
                raise ValueError('{} ({}): cannot open {} ({})'.format(path, what, level, exc.strerror)) from exc
            os.close(fd)
            fd = child
            problem = _level_problem(os.fstat(fd), level, path, what)
            if problem:
                raise ValueError(problem)
        return fd
    except BaseException:
        os.close(fd)
        raise


def check_root_mapping(mapping, environment=None):
    """Native tools run as root: the top-level cds.lib and its directories must pass strict_path_problem
    (ValueError).  Returns warnings: included mapping files others can modify or that are not root's, and include
    lines that could not be checked (variable without a value)."""
    problem = strict_path_problem(mapping, 'library mapping')
    if problem:
        raise ValueError('Refusing to run native tools as root with this library mapping: ' + problem +
                         '. Fix the owner and permissions, or run Flux as the workspace owner.')
    found, unchecked = mapping_include_chain(mapping, environment)
    warnings = []
    for included in found:
        info = os.stat(str(included))
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            warnings.append('Included library mapping {} is uid={} mode={:04o}: others can modify it, and root would '
                            'read it (expected uid 0 and no group/other write)'.format(
                                included, info.st_uid, stat.S_IMODE(info.st_mode)))
    for line in unchecked:
        warnings.append('Included library mapping unchecked (variable not set or file unreadable): ' + line)
    return warnings


def helper_directories(executable):
    """Use helpers belonging to the selected installation, including symlinks: the helper folders of every
    installation the executable belongs to (install_roots), then the directories of its real and given paths."""
    kept = Path(keep_path(executable))
    real = kept.resolve()
    candidates = []
    for root, tools in install_roots(kept):
        candidates += [root / 'tools' / 'bin', tools / 'bin', tools / 'dfII' / 'bin']
    candidates += [real.parent, kept.parent]
    result = []
    for path in candidates:
        if path.is_dir() and str(path) not in result:
            result.append(str(path))
    return result


def _executable(value, search_path):
    if not value:
        return None
    value = os.path.expanduser(str(value))
    found = value if '/' in value else (shutil.which(value, path=search_path) or '')
    if not found:
        return None
    candidate = keep_path(found)                 # checked and returned as the same string the runner gets
    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return candidate
    return None


def resolve_mapping(workspace, cds_lib=None):
    """Resolve a library mapping relative to its selected workspace."""
    base = Path(workspace).expanduser().resolve()
    mapping = Path(cds_lib).expanduser() if cds_lib else base / 'cds.lib'
    if not mapping.is_absolute():
        mapping = base / mapping
    return mapping.resolve()


def _source_environment(source):
    """Complete an older partial snapshot only from its matching live editor."""
    captured = _captured_environment(source.get('environment', {}))
    if any(key not in captured for key in NATIVE_ISOLATION_KEYS) and source.get('pid'):
        live = _process(source['pid'])
        if (live and live['uid'] == source.get('uid')
                and live['executable'] == source.get('executable')
                and live['workspace'] == source.get('workspace')):
            captured = dict(_captured_environment(live['environment']), **captured)
    return captured


def discover_runtime(context=None, workspace=None, cds_lib=None):
    global LAST_RUNTIME
    context = context or {}
    requested = workspace or context.get('workspace') or os.environ.get('TFGEN_WORKSPACE')
    initial = _workspace(requested or os.environ.get('TFGEN_LAUNCH_CWD') or os.getcwd())
    if initial is None and not requested:
        initial = _workspace(ROOT.parent)
    source = context.get('source_process')
    if not isinstance(source, dict):
        source = discover_source_process(initial)
    if source:
        if not isinstance(source.get('uid'), int) or (os.geteuid() != 0 and source['uid'] != os.getuid()):
            raise ValueError('The invoking Virtuoso belongs to a different user.')
    if requested:
        target_workspace = Path(requested).expanduser().resolve()
        if not target_workspace.is_dir():
            raise ValueError('The selected workspace does not exist.')
    else:
        target_workspace = initial or (Path(source['workspace']) if source else None)
    if target_workspace is None:
        raise ValueError(NO_WORKSPACE + ' Put the project beside the workspace cds.lib, launch from a layout menu, or set TFGEN_WORKSPACE in flux_config.sh.')
    target_workspace = target_workspace.resolve()
    mapping_value = cds_lib or context.get('cds_lib') or os.environ.get('TFGEN_CDS_LIB')
    mapping = resolve_mapping(target_workspace, mapping_value)
    if not mapping.is_file():
        raise ValueError('No library mapping file was found. Select cds.lib or set TFGEN_CDS_LIB in flux_config.sh.')
    environment = {key: value for key, value in os.environ.items()
                   if key in ENVIRONMENT_KEYS and key not in NATIVE_ISOLATION_KEYS}
    original = original_python_environment(os.environ)
    # Unknown legacy states do not authorize inheriting interpreter-only values.
    environment.update(original or {key: None for key in NATIVE_ISOLATION_KEYS})
    if original is None and 'TFGEN_CAPTURED_LD_LIBRARY_PATH' in os.environ:
        captured_loader = os.environ['TFGEN_CAPTURED_LD_LIBRARY_PATH']
        if captured_loader:
            environment['LD_LIBRARY_PATH'] = captured_loader
        else:
            # An interpreter-only loader path must not reach native children
            # when the invoking Cadence environment had no loader override.
            environment['LD_LIBRARY_PATH'] = None
    if source:
        environment.update(_source_environment(source))
    # A menu's E rows capture the actual current editor session, including nil;
    # unlike /proc they also see session-local environment updates in the CIW.
    environment.update(_captured_environment(context.get('environment', {})))
    explicit = os.environ.get('TFGEN_VIRTUOSO')
    binary = _executable(explicit or (source or {}).get('executable') or 'virtuoso', environment.get('PATH'))
    found_by, warnings = None, []
    if not binary and not explicit and not source:
        offered = site_detect.installations('virtuoso', dict(os.environ, PATH=environment.get('PATH') or ''), mapping)
        if offered:
            binary, found_by = offered[0]
            if len(offered) > 1:
                warnings.append('Virtuoso {} is used ({}); also installed: {}. TFGEN_VIRTUOSO selects another one.'.format(
                    binary, found_by, ', '.join(path for path, _source in offered[1:])))
    if not binary:
        raise ValueError('Cannot find a usable Virtuoso executable. Launch Flux from its layout menu, or set TFGEN_VIRTUOSO in flux_config.sh.')
    env_file = cadence_env_file(default=default_cadence_env())   # same discovery as nport_checks: bridge script beside Flux / on PATH
    run_user = os.environ.get('TFGEN_RUN_USER') if os.geteuid() == 0 else pwd.getpwuid(os.getuid()).pw_name
    if not run_user and source:
        run_user = pwd.getpwuid(source['uid']).pw_name
    if not run_user:
        owner = ROOT.stat().st_uid
        if owner != 0:
            run_user = pwd.getpwuid(owner).pw_name
    mine = os.getuid()
    wrong = [(p, _perm_text(p)) for p in (target_workspace, mapping) if not _owned_by_current_uid(p)]
    if not run_user and not wrong:
        # Running as the same account that owns the workspace (e.g. a root-owned lab setup): nothing to drop to.
        run_user = pwd.getpwuid(mine).pw_name
    if not run_user:
        raise ValueError('Cannot choose the design user: Flux runs as uid {} but {} not owned by it (expected uid {}). '
                         'Run Flux as the workspace owner, or set TFGEN_RUN_USER in flux_config.sh.'.format(
                             mine, '; '.join('{} is {}'.format(p, t) for p, t in wrong), mine))
    if pwd.getpwnam(run_user).pw_uid == 0:
        if wrong:
            raise ValueError('Refusing to run native tools as root: {} not owned by the running account (expected '
                             'uid {}). Run Flux as that user, or set TFGEN_RUN_USER to the workspace owner.'.format(
                                 '; '.join('{} is {}'.format(p, t) for p, t in wrong), mine))
        problem = strict_path_problem(target_workspace, 'workspace')
        if problem:
            raise ValueError('Refusing to run native tools as root: ' + problem +
                             '. Fix the owner and permissions, or run Flux as the workspace owner.')
        warnings += check_root_mapping(mapping, environment)
    license_path = None
    if not env_file:
        license_path = site_detect.license_file(binary, environment)
        if license_path:
            environment['CDS_LIC_FILE'] = license_path
    helpers = helper_directories(binary)
    snapshot = dict(workspace=str(target_workspace), cds_lib=str(mapping), virtuoso=binary,
        user=run_user, environment=environment, env_file=env_file,
        helper_dirs=helpers, source='explicit configuration' if explicit else
        ('running Virtuoso' if source else found_by or 'launch PATH'), license_file=license_path, source_pid=(source or {}).get('pid'), warnings=warnings,
        design_root=os.environ.get('TFGEN_DESIGN_ROOT') or None)
    LAST_RUNTIME = snapshot
    return snapshot


DEFAULT_CADENCE_ENV = None            # optional fixed default (tests / local patches); normally found by default_cadence_env()
BRIDGE_ENV_NAME = 'cadence_bridge_env.sh'


def default_cadence_env():
    """A Cadence bridge environment script found without configuration: ``DEFAULT_CADENCE_ENV`` when set, else
    ``cadence_bridge_env.sh`` beside the Flux folder, else on PATH; None when there is none."""
    if DEFAULT_CADENCE_ENV:
        return DEFAULT_CADENCE_ENV
    beside = CONFIG_ROOT.parent / BRIDGE_ENV_NAME
    if beside.is_file():
        return str(beside)
    import shutil
    return shutil.which(BRIDGE_ENV_NAME)

CONFIG_ROOT = Path(__file__).resolve().parent                     # where flux_config.sh lives (the application)


def _config_value(key):
    """``key`` from flux_config.sh beside Flux (``KEY=value`` / ``export KEY=value``), or None."""
    import shlex
    path = CONFIG_ROOT / 'flux_config.sh'
    if not path.is_file():
        return None
    value = None
    for line in path.read_text(errors='replace').splitlines():
        line = line.strip()
        if line.startswith('export '):
            line = line[7:].strip()
        if line.startswith(key + '='):
            try:
                parts = shlex.split(line[len(key) + 1:], comments=True)
            except ValueError:
                continue
            value = parts[0] if parts else ''
    return value or None


def cadence_env_file(default=None):
    """The native Cadence environment script, as the EMX / Virtuoso children use it: ``TFGEN_CADENCE_ENV`` (the
    environment, which flux_config.sh feeds through the launcher), else flux_config.sh's ``TFGEN_CADENCE_ENV``, else
    ``default`` when that file exists (callers that need a licensed tool, e.g. nport_checks' Spectre, pass
    ``default_cadence_env()``), else None.  A configured but missing script is an error."""
    configured = os.environ.get('TFGEN_CADENCE_ENV')
    if not configured:
        configured = _config_value('TFGEN_CADENCE_ENV')
        if configured and not Path(configured).expanduser().is_absolute():
            configured = str(CONFIG_ROOT / configured)   # flux_config.sh paths are anchored to the project directory
    if configured:
        path = Path(configured).expanduser().resolve()
        if not path.is_file():
            raise ValueError('TFGEN_CADENCE_ENV must name an existing readable environment script.')
        return str(path)
    if default and Path(default).is_file():
        return str(Path(default).resolve())
    return None


LICENSE_HINT = ('No usable Cadence license/environment: set TFGEN_CADENCE_ENV (path of the Cadence environment script, '
                'e.g. cadence_bridge_env.sh) or CDS_LIC_FILE (license server or file) in flux_config.sh or the launching environment.')


def license_hint(text):
    """LICENSE_HINT when a line of ``text`` looks like a Cadence license checkout failure, else ''."""
    for low in str(text or '').lower().splitlines():     # one line: every log names a license somewhere
        if 'license' in low and any(words in low for words in ('check out', 'unable to', 'cannot')):
            return LICENSE_HINT
    return ''


ROOT_EMX_OFF = ('0', 'no', 'false', 'off')


def root_native_allowed(runtime):
    """Whether native EM tools (EMX) may run as root for this runtime: (allowed, why).

    The design user is the account that opened the design (the running Virtuoso's owner, the workspace owner, or
    TFGEN_RUN_USER); in a multi-user setup that is a non-root account and nothing changes.  When it is root itself
    (a single-user machine where everything runs as root, and the workspace already passed the root-for-root
    checks of discover_runtime), root runs EMX like it runs the layout.  TFGEN_ALLOW_ROOT=0 (environment or
    flux_config.sh) refuses it; TFGEN_ALLOW_ROOT=1 states it explicitly."""
    name = (runtime or {}).get('user')
    if not _is_root_account(name):
        return True, None
    flag = os.environ.get('TFGEN_ALLOW_ROOT')
    if flag is None:
        flag = _config_value('TFGEN_ALLOW_ROOT')
    flag = (flag or '').strip().lower()
    if flag in ROOT_EMX_OFF:
        return False, 'TFGEN_ALLOW_ROOT={} refuses native EM runs as root'.format(flag)
    if flag in ('1', 'yes', 'true', 'on'):
        return True, 'TFGEN_ALLOW_ROOT=1'
    return True, 'the design was opened by root (root-for-root, as for the layout)'


def public_runtime(snapshot):
    return {key: value for key, value in snapshot.items() if key not in ('environment', 'license_file')}


def permitted_library(library_path, workspace, technology, context=None, runtime=None):
    """Authorize one natively resolved mapped design library, never a whole disk.

    ``runtime`` is the snapshot that will execute the job (the identity, installation and mapping of the run): all
    protection decisions are made from it, never from whatever runtime was discovered last."""
    if not isinstance(runtime, dict) or not runtime.get('virtuoso'):
        raise ValueError('Authorizing a library needs the runtime snapshot that will run the job.')
    target = Path(library_path).expanduser().resolve()
    binding = Path(technology.get('library_path') or '').expanduser().resolve()
    if target != binding or not target.is_dir():
        raise ValueError('The design-library path changed. Reload its current workspace mapping.')
    # the mapping that runs the job is the snapshot's; a caller naming another one is refused, never preferred
    mapping = runtime.get('cds_lib') or (context or {}).get('cds_lib') or technology.get('cds_lib') or str(Path(workspace) / 'cds.lib')
    for named in ((context or {}).get('cds_lib'), technology.get('cds_lib')):
        if named and runtime.get('cds_lib') and Path(named).expanduser().resolve() != Path(runtime['cds_lib']).resolve():
            raise ValueError('The library mapping differs from the one this runtime executes with. Reload the library.')
    if not Path(workspace).is_dir() or not Path(mapping).is_file():
        raise ValueError('The target must come from an existing workspace library mapping.')
    library, tech_name = technology.get('library'), technology.get('technology')
    if not library or not tech_name or library == tech_name:
        raise ValueError('Technology libraries cannot be generation targets. Select an attached design library.')
    if any(part.lower() in ('pdk', 'pdks', 'foundry') for part in target.parts):
        raise ValueError('Foundry installation directories are protected. Select a design library.')
    if any(_within(target, root) for root, _ in install_roots(runtime['virtuoso'])):
        raise ValueError('Cadence installation libraries are protected. Select a writable design library.')
    tech_path = technology.get('technology_path')
    if tech_path:
        tech_path = Path(tech_path).expanduser().resolve()
        tech_dir = tech_path if tech_path.is_dir() else tech_path.parent
        if _within(target, tech_dir):
            raise ValueError('The target is inside its technology library. Foundry libraries are protected.')
    if context and context.get('library_path') and Path(context['library_path']).resolve() != target:
        raise ValueError('The authorized target-library binding changed. Reload the library.')
    explicit_root = runtime.get('design_root')            # recorded when the snapshot was made, not read live
    if explicit_root:
        design_root = Path(explicit_root).expanduser().resolve()
        if design_root == Path('/') or not design_root.is_dir() or not _within(target, design_root):
            raise ValueError('The selected library is outside TFGEN_DESIGN_ROOT. Select a library in that configured design directory.')
    if _is_root_account(runtime.get('user')):
        _check_root_target(target, workspace, explicit_root, mapping, runtime.get('environment'))
    return target


def _is_root_account(name):
    try:
        return pwd.getpwnam(name).pw_uid == 0
    except (KeyError, TypeError):
        return False


def _check_root_target(target, workspace, design_root, mapping, environment=None):
    """Native tools run as root: write only inside the workspace or TFGEN_DESIGN_ROOT, and every one of the library,
    the workspace and the mapping must pass strict_path_problem (root-owned, not group/other-writable, up to /)."""
    roots = [Path(workspace).expanduser().resolve()]
    if design_root:
        roots.append(Path(design_root).expanduser().resolve())
    if not any(_within(target, root) for root in roots):
        raise ValueError('Refusing to write {} as root: it is outside the workspace {} and TFGEN_DESIGN_ROOT. Select a '
                         'library inside one of them.'.format(target, roots[0]))
    for path, what in ((target, 'design library'), (roots[0], 'workspace')):
        problem = strict_path_problem(path, what)
        if problem:
            raise ValueError('Refusing to write as root: ' + problem)
    check_root_mapping(Path(mapping), environment)
