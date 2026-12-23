"""Temporary directories a second (native) account can reach.

Several tests hand a directory to the native Cadence account (NATIVE_USER, when run
as root) through ``runuser``.  That account must be able to traverse every
ancestor of the directory, and of the source tree when it imports project
modules.  A TMPDIR inside a private (0700) directory, as in an isolated
copy, breaks that, so these helpers pick a reachable temporary base (TMPDIR,
else /tmp) or skip the test with the reason instead of failing.
"""
import os
import pwd
import stat
import tempfile
from pathlib import Path

import edition_data

# FLUX_NATIVE_USER, else the account edition_data.json names for this installation
NATIVE_USER = os.environ.get('FLUX_NATIVE_USER') or edition_data.get('native_test_user') or 'cadence'


def _reachable(path, user):
    """Every ancestor of ``path`` (and ``path``) is searchable by ``user``."""
    try:
        account = pwd.getpwnam(user) if isinstance(user, str) else user
    except KeyError:
        return False
    groups = {account.pw_gid} | {g.gr_gid for g in __import__('grp').getgrall() if account.pw_name in g.gr_mem}
    path = Path(path).resolve()
    for directory in [path] + list(path.parents):
        try:
            info = directory.stat()
        except OSError:
            return False
        mode = stat.S_IMODE(info.st_mode)
        if account.pw_uid == 0 or (info.st_uid == account.pw_uid and mode & stat.S_IXUSR) or \
                (info.st_gid in groups and mode & stat.S_IXGRP) or mode & stat.S_IXOTH:
            continue
        return False
    return True


def native_tmp_base(user=NATIVE_USER):
    """A temporary base directory ``user`` can traverse, or None."""
    for base in (tempfile.gettempdir(), '/tmp'):
        if os.path.isdir(base) and _reachable(base, user):
            return base
    return None


def native_tempdir(testcase, user=NATIVE_USER, **kwargs):
    """TemporaryDirectory under a base ``user`` can reach (skips otherwise)."""
    base = native_tmp_base(user)
    if base is None:
        testcase.skipTest('no temporary directory reachable by native account %s (TMPDIR and /tmp have a '
                          'private ancestor)' % user)
    return tempfile.TemporaryDirectory(dir=base, **kwargs)


def require_reachable(testcase, path, user=NATIVE_USER):
    if not _reachable(path, user):
        testcase.skipTest('native account %s cannot traverse %s (private ancestor directory); run the suite '
                          'from a tree it can read' % (user, path))
