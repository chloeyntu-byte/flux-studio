"""Which Flux this is: the git commit of the Flux folder itself, else the VERSION file of a packaged copy.

Standard library only; used by flux_api.version() and by packagers that write a VERSION file.  A Flux folder inside another git repository (e.g. the
``flux`` folder of a Design Studio installation) never reports that repository's commit: git is trusted only when
its top level is the Flux folder itself.  git 1.8 has no ``-C``: commands run with cwd = the folder.
"""
from pathlib import Path

from _vendor.vco_shared import edautil

ROOT = Path(__file__).resolve().parent
VERSION_FILE_SCHEMA = 'flux.version.file.v1'


def git_identity(root=ROOT):
    """{commit, dirty} from git when ``root`` is the top level of its own checkout, else None (edautil.git_identity)."""
    return edautil.git_identity(root)


def identity(root=ROOT, version_file=None):
    """{commit, dirty, source[, release]}: source 'git', 'VERSION' (packaged copy) or 'unknown'.

    Uses this module's git_identity (so a packaged copy and tests that replace it behave alike), then reads the
    VERSION file with the shared rule (edautil.identity on a folder that is never a git top level)."""
    found = git_identity(root)
    if found:
        return dict(found, source='git')
    path = Path(version_file) if version_file is not None else Path(root) / 'VERSION'
    return edautil.identity(path.parent / '.flux-no-git', version_file=path)


_PRODUCER = None


def producer():
    """{tool, version, commit, dirty} for the files a run leaves (contract v1.5 item 6).  Read once per process, at the
    first call: a window that stays open while its folder is updated keeps naming the Flux it was started from."""
    global _PRODUCER
    if _PRODUCER is None:
        found = identity()
        _PRODUCER = dict(tool='flux', version=found.get('release') or found.get('commit'), commit=found.get('commit'),
                         dirty=found.get('dirty'))
    return dict(_PRODUCER)


def version_file(root, release):
    """Content of the VERSION file of a package built from ``root`` (commit None when root is not its own repo)."""
    return edautil.version_file(root, release, schema=VERSION_FILE_SCHEMA)
