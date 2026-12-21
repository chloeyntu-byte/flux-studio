"""Which Flux this is: the git commit of the Flux folder itself, else the VERSION file of a packaged copy.

Standard library only; used by flux_api.version() and by packagers that write a VERSION file.  A Flux folder inside another git repository (e.g. the
``flux`` folder of a Design Studio installation) never reports that repository's commit: git is trusted only when
its top level is the Flux folder itself.  git 1.8 has no ``-C``: commands run with cwd = the folder.
"""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
VERSION_FILE_SCHEMA = 'flux.version.file.v1'
# Release of this source tree (a packaged copy's VERSION file carries its own ``release``).
RELEASE = '1.3.3'


def _git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    try:
        done = subprocess.run(('git',) + args, cwd=str(root), env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return done.stdout.decode('utf-8', 'replace').strip() if done.returncode == 0 else None


def git_identity(root=ROOT):
    """{commit, dirty} from git when ``root`` is the top level of its own checkout, else None."""
    root = Path(root).resolve()
    top = _git(root, 'rev-parse', '--show-toplevel')
    if not top:
        return None
    try:
        if Path(top).resolve() != root:
            return None                       # a parent repository (e.g. Design Studio): not Flux's commit
    except OSError:
        return None
    commit = _git(root, 'rev-parse', 'HEAD') or ''
    if len(commit) != 40:
        return None
    status = _git(root, 'status', '--porcelain', '--untracked-files=no')
    return dict(commit=commit, dirty=None if status is None else bool(status))


def identity(root=ROOT, version_file=None):
    """{commit, dirty, source[, release]}: source 'git', 'VERSION' (packaged copy) or 'unknown'."""
    found = git_identity(root)
    if found:
        return dict(found, source='git')
    path = Path(version_file) if version_file is not None else Path(root) / 'VERSION'
    try:
        stored = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(stored, dict):
            raise ValueError('VERSION is not an object')
    except (OSError, ValueError):
        return dict(commit=None, dirty=None, source='unknown')
    commit = stored.get('commit')
    commit = commit if isinstance(commit, str) and commit else None
    out = dict(commit=commit, dirty=stored.get('dirty') if commit else None,
               source='VERSION' if commit else 'unknown')
    if stored.get('release'):
        out['release'] = stored['release']
    return out


def version_file(root, release):
    """Content of the VERSION file of a package built from ``root`` (commit None when root is not its own repo)."""
    found = git_identity(root)
    return dict(schema=VERSION_FILE_SCHEMA, commit=found['commit'] if found else None,
                dirty=found['dirty'] if found else None, source='git' if found else 'unknown', release=release)
