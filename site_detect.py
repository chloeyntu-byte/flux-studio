"""What this machine offers when nothing is configured: Cadence installations, a license file, known workspaces.

Used after the explicit settings, the running editor and PATH (runtime_config).  Only a bounded set of places is
looked at: the installation variables of the environment, the installation a workspace's cds.lib points into, the
folders beside another Cadence tool on PATH, and the usual installation prefixes.  Nothing is executed, and a program
that other users of the machine could replace is not taken.  ``FLUX_SITE_SEARCH=no`` switches the search off.
"""
import glob
import json
import os
import pwd
import re
import shutil
from pathlib import Path

INSTALL_VARIABLES = ('CDSHOME', 'IC_HOME', 'CDS_ROOT', 'CDS_INST_DIR', 'CDSDIR')
PREFIXES = tuple(base + name for base in ('/opt/', '/usr/local/', '/usr/', '/tools/', '/eda/', '/cad/', '/apps/',
                                          '/software/', '/home/', '/home/eda/', '/opt/eda/', '/opt/cad/', '/usr/eda/',
                                          '/tools/eda/', '/eda/tools/', '/')
                 for name in ('cadence', 'Cadence', 'cds'))
FOLDERS = dict(virtuoso=('IC[0-9]*', 'ICADVM*', 'IC_*'), spectre=('SPECTRE*', 'MMSIM*'), emx=('EMX*', 'INTEGRAND*'))
PROGRAMS = dict(virtuoso=('tools/dfII/bin', 'tools*/dfII/bin', 'tools/bin', 'bin'), spectre=('tools/bin', 'bin'),
                emx=('bin', 'tools/bin', 'emx64*'))
RECENT_LIMIT = 8


def enabled(environ=None):
    environ = os.environ if environ is None else environ
    return environ.get('FLUX_SITE_SEARCH', 'yes').strip().lower() not in ('0', 'no', 'off', 'false')


def _version(folder):
    """Sort key, newest last: IC618 -> (6, 1, 8), IC231 -> (23, 1), IC06.18.030 -> (6, 18, 30)."""
    text = re.sub(r'^[A-Za-z_-]+', '', folder.name)
    parts = [int(p) for p in re.findall(r'\d+', text)]
    if len(parts) == 1 and '.' not in text:
        digits = str(parts[0])
        if len(digits) == 3 and digits[0] in '12':
            parts = [int(digits[:2]), int(digits[2])]
        else:
            parts = [int(d) for d in digits]
    return (not folder.name.startswith('ICADVM'), parts, folder.name)


def _safe(path):
    """Not a program another user of the machine could replace.  Root takes no file or folder that a login account
    owns or a group can write (an unpacked installation often keeps an owner id that no account has); other accounts
    accept an installation owned by any tool administrator."""
    real = Path(os.path.realpath(str(path)))
    root = os.geteuid() == 0
    try:
        for item in (real, real.parent):
            info = item.stat()
            if info.st_mode & (0o022 if root else 0o002):
                return False
            if root and info.st_uid != 0:
                try:
                    pwd.getpwuid(info.st_uid)
                    return False
                except KeyError:
                    pass
    except OSError:
        return False
    return True


def program(root, tool):
    """``tool`` inside the installation ``root``, or None."""
    for folder in PROGRAMS[tool]:
        for path in sorted(glob.glob(os.path.join(glob.escape(str(root)), folder, tool))):
            if os.path.isfile(path) and os.access(path, os.X_OK) and _safe(path):
                return path
    return None


def mapping_installations(mapping):
    """Installations named by the absolute paths of a cds.lib (``<IC>/tools/dfII/...``, ``<IC>/share/cdssetup/...``)."""
    try:
        text = Path(mapping).read_text(errors='replace')
    except (OSError, TypeError):
        return []
    found = []
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].upper() not in ('DEFINE', 'SOFTDEFINE', 'INCLUDE', 'SOFTINCLUDE'):
            continue
        path = os.path.expandvars(words[-1].strip('"'))
        match = re.match(r'(/.+?)/(?:tools[^/]*/dfII|share/cdssetup)(?:/|$)', path)
        if match and Path(match.group(1)) not in found:
            found.append(Path(match.group(1)))
    return found


def installations(tool, environ=None, mapping=None):
    """[(program, source)] for ``tool`` ('virtuoso', 'spectre', 'emx'), best first, without duplicates."""
    environ = os.environ if environ is None else environ
    if not enabled(environ):
        return []
    import runtime_config
    roots = []                                                     # (folder, source), in order of preference
    if tool == 'virtuoso':
        roots += [(Path(environ[name]).expanduser(), name) for name in INSTALL_VARIABLES if environ.get(name)]
        roots += [(path, 'cds.lib of the workspace') for path in mapping_installations(mapping)]
    parents = []
    for other in ('virtuoso', 'spectre', 'strmout', 'emx'):
        path = shutil.which(other, path=environ.get('PATH'))
        for root, _tools in runtime_config.install_roots(path) if path else ():
            parents.append((root.parent, 'beside ' + other))
    for root, _source in list(roots):
        parents.append((root.parent, 'beside ' + root.name))
    for parent, source in parents + [(Path(prefix), 'usual installation folder') for prefix in PREFIXES]:
        folders = []
        for pattern in FOLDERS[tool]:
            folders += [Path(p) for p in glob.glob(os.path.join(glob.escape(str(parent)), pattern)) if os.path.isdir(p)]
        roots += [(folder, source) for folder in sorted(set(folders), key=_version, reverse=True)]
    result, seen = [], set()
    for root, source in roots:
        path = program(root, tool)
        real = os.path.realpath(path) if path else None
        if path and real not in seen:
            seen.add(real)
            result.append((path, source))
    return result


def license_file(executable, environ=None):
    """A license file that belongs to the installation of ``executable`` when the environment names none, else None."""
    import runtime_config
    environ = os.environ if environ is None else environ
    if not enabled(environ) or environ.get('CDS_LIC_FILE') or environ.get('LM_LICENSE_FILE'):
        return None
    for root, _tools in runtime_config.install_roots(executable):
        for path in (root / 'share' / 'license' / 'license.dat', root.parent / 'license' / 'license.dat',
                     root.parent / 'license.dat', root / 'license' / 'license.dat'):
            if path.is_file() and os.access(str(path), os.R_OK):
                return str(path)
    return None


# --- workspaces ---------------------------------------------------------------------------------------------------------
def recent_file(environ=None):
    environ = os.environ if environ is None else environ
    base = environ.get('XDG_CONFIG_HOME')
    if not base or not os.path.isabs(base):
        base = os.path.join(os.path.expanduser('~'), '.config')
    return Path(base) / 'flux' / 'recent.json'


def recent(environ=None):
    """[{workspace, cds_lib, library}] of the libraries loaded before, newest first; vanished ones are left out."""
    try:
        rows = json.loads(recent_file(environ).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    keys = ('workspace', 'cds_lib', 'library')
    return [{key: row[key] for key in keys} for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and all(isinstance(row.get(key), str) and row[key] for key in keys)
            and os.path.isfile(row['cds_lib'])][:RECENT_LIMIT]


def remember(workspace, cds_lib, library, environ=None):
    """Put a loaded library at the top of ``recent``; a home that cannot be written is no error."""
    row = dict(workspace=str(workspace), cds_lib=str(cds_lib), library=str(library))
    rows = [row] + [old for old in recent(environ) if old != row]
    path = recent_file(environ)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name('%s.%d' % (path.name, os.getpid()))
        temporary.write_text(json.dumps(rows[:RECENT_LIMIT], indent=1) + '\n', encoding='utf-8')
        os.replace(str(temporary), str(path))
    except OSError:
        return False
    return True


def workspaces(near=None, environ=None):
    """[(cds.lib, source)] worth offering: near the launch folder, loaded before, open in Virtuoso, in the home."""
    import runtime_config
    environ = os.environ if environ is None else environ
    rows = []
    for start in (environ.get('TFGEN_CDS_LIB'), environ.get('TFGEN_WORKSPACE'), environ.get('TFGEN_LAUNCH_CWD'), near):
        folder = runtime_config._workspace(start) if start else None
        if folder:
            rows.append((folder / 'cds.lib', 'this folder'))
    rows += [(Path(row['cds_lib']), 'used before') for row in recent(environ)]
    if enabled(environ):
        rows += [(Path(folder) / 'cds.lib', 'open in Virtuoso') for folder in runtime_config.editor_workspaces()]
        rows.append((Path(os.path.expanduser('~')) / 'cds.lib', 'home folder'))
    result, seen = [], set()
    for path, source in rows:
        if path.is_file() and str(path.resolve()) not in seen:
            seen.add(str(path.resolve()))
            result.append((str(path), source))
    return result
