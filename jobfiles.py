"""File I/O inside a job directory that belongs to (or was handed to) another account.

A privileged Flux (root running the tools for a design account) must not write into a directory the account can
rewrite by following a path: the account may plant symlinks, hard links or files of its own.  Everything here works
from an open directory descriptor, never follows a symlink and checks what it opened:

* ``create`` / ``write_new``   a new file: ``O_CREAT | O_EXCL | O_NOFOLLOW`` -- an existing name (a planted file or
  link) is refused;
* ``rewrite``                  a file that must be written again: opened ``O_NOFOLLOW`` and ``fstat``-checked (regular
  file, single link, owned by the writing account) before ``ftruncate``;
* ``replace``                  write a temporary file and rename it over the name, relative to the directory;
* ``append``                   ``O_APPEND | O_NOFOLLOW`` of an existing file, same checks as ``rewrite``;
* ``read``                     ``O_NOFOLLOW``, regular file only.

Every function takes the job directory as a path and opens it itself with ``O_NOFOLLOW | O_DIRECTORY``; the levels
above a job directory are root's (cadence.job_dir), so only its last component needs that.
"""
import os
import stat

_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_DIR = os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW


class JobFileError(ValueError):
    pass


class JobFileExists(JobFileError, FileExistsError):
    """The name is already taken (a planted or left-over file or link): refused."""


def _directory(directory):
    try:
        return os.open(str(directory), _DIR)
    except OSError as exc:
        raise JobFileError('Job directory {} is not a real directory ({}).'.format(directory, exc.strerror)) from exc


def _owner_ids(owner, dfd):
    """(uid, gid) to hand a new file to: ``owner`` is a pair, or ``'dir'`` for the directory's own owner."""
    if owner == 'dir':
        info = os.fstat(dfd)
        return info.st_uid, info.st_gid
    return owner


def _check_open(fd, shown, owner=None, dfd=None, single_link=True):
    """The opened file is a regular, single-link file of the expected owner: ``owner`` None = the writing uid,
    ``'dir'`` = the owner of the job directory, an int = that uid."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise JobFileError('{} is not a regular file.'.format(shown))
    if single_link and info.st_nlink != 1:
        raise JobFileError('{} has {} hard links; refusing to write it.'.format(shown, info.st_nlink))
    expected = os.geteuid() if owner is None else (os.fstat(dfd).st_uid if owner == 'dir' else owner)
    if info.st_uid != expected:
        raise JobFileError('{} belongs to uid {} (expected {}); refusing to write it.'.format(shown, info.st_uid, expected))
    return info


def create(directory, name, mode=0o644, owner=None, read=False):
    """Create a new file ``name`` in ``directory`` and return its open descriptor (``owner``: (uid, gid) to hand it
    to, applied on the descriptor).  An existing entry of that name -- file, symlink or anything else -- is an error."""
    dfd = _directory(directory)
    try:
        flags = (os.O_RDWR if read else os.O_WRONLY) | os.O_CREAT | os.O_EXCL | _NOFOLLOW
        try:
            fd = os.open(name, flags, mode, dir_fd=dfd)
        except FileExistsError as exc:
            raise JobFileExists('{}/{} already exists (planted or left over); refusing to write through it.'.format(
                directory, name)) from exc
        except OSError as exc:
            raise JobFileError('Cannot create {}/{}: {}'.format(directory, name, exc.strerror)) from exc
        try:
            os.fchmod(fd, mode)
            if owner is not None and os.geteuid() == 0:
                ids = _owner_ids(owner, dfd)
                os.fchown(fd, ids[0], ids[1])
        except BaseException:
            os.close(fd)
            raise
        return fd
    finally:
        os.close(dfd)


def make_dir(directory, name, mode=0o755, owner=None):
    """Create the sub-directory ``name`` of ``directory`` (an existing real directory is fine; a symlink or a file of
    that name is refused).  ``owner``: (uid, gid) or ``'dir'``, applied when running as root."""
    dfd = _directory(directory)
    try:
        try:
            os.mkdir(name, mode, dir_fd=dfd)
            created = True
        except FileExistsError:
            created = False
        except OSError as exc:
            raise JobFileError('Cannot create {}/{}: {}'.format(directory, name, exc.strerror)) from exc
        try:
            fd = os.open(name, _DIR, dir_fd=dfd)
        except OSError as exc:
            raise JobFileError('{}/{} exists but is not a real directory ({}).'.format(directory, name, exc.strerror)) from exc
        try:
            if created:
                os.fchmod(fd, mode)
                if owner is not None and os.geteuid() == 0:
                    ids = _owner_ids(owner, dfd)
                    os.fchown(fd, ids[0], ids[1])
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def append(directory, name, data, mode=0o644, owner='dir'):
    """Append ``data`` to ``name``: created when absent (exclusive, owner as in ``create``), else opened like
    ``rewrite(append=True)`` (no symlink, regular, single link, expected owner)."""
    try:
        fd = create(directory, name, mode, owner)
    except JobFileExists:
        rewrite(directory, name, data, owner=owner, append=True)
        return
    with os.fdopen(fd, 'wb') as handle:
        handle.write(_as_bytes(data))


def _as_bytes(data):
    return data if isinstance(data, bytes) else data.encode('utf-8')


def write_new(directory, name, data, mode=0o644, owner=None):
    fd = create(directory, name, mode, owner)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(_as_bytes(data))


def rewrite(directory, name, data, owner=None, append=False):
    """Write ``data`` into the existing regular file ``name`` (truncating it unless ``append``): refused for a
    symlink, a non-regular file, a file with other links or another owner (default: the writing uid)."""
    dfd = _directory(directory)
    try:
        try:
            fd = os.open(name, os.O_WRONLY | _NOFOLLOW | (os.O_APPEND if append else 0), dir_fd=dfd)
        except OSError as exc:
            raise JobFileError('Cannot open {}/{} for writing: {}'.format(directory, name, exc.strerror)) from exc
        try:
            _check_open(fd, '{}/{}'.format(directory, name), owner, dfd)
            if not append:
                os.ftruncate(fd, 0)
            with os.fdopen(fd, 'ab' if append else 'wb') as handle:
                fd = None
                handle.write(_as_bytes(data))
        finally:
            if fd is not None:
                os.close(fd)
    finally:
        os.close(dfd)


def replace(directory, name, data, mode=0o644, owner=None):
    """Atomically replace ``name``: a new temporary file (exclusive, no symlink) renamed over it relative to the
    directory descriptor."""
    dfd = _directory(directory)
    temporary = name + '.tmp'
    try:
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, mode, dir_fd=dfd)
        except OSError as exc:
            raise JobFileError('Cannot create {}/{}: {}'.format(directory, temporary, exc.strerror)) from exc
        try:
            os.fchmod(fd, mode)
            if owner is not None and os.geteuid() == 0:
                ids = _owner_ids(owner, dfd)
                os.fchown(fd, ids[0], ids[1])
            with os.fdopen(fd, 'wb') as handle:
                fd = None
                handle.write(_as_bytes(data))
            os.rename(temporary, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            if fd is not None:
                os.close(fd)
            try:
                os.unlink(temporary, dir_fd=dfd)
            except OSError:
                pass
            raise
    finally:
        os.close(dfd)


def read(directory, name, limit=64 * 1024 * 1024):
    """Contents of the regular file ``name`` (a symlink or non-regular file is refused)."""
    dfd = _directory(directory)
    try:
        try:
            fd = os.open(name, os.O_RDONLY | _NOFOLLOW, dir_fd=dfd)
        except OSError as exc:
            raise JobFileError('Cannot read {}/{}: {}'.format(directory, name, exc.strerror)) from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise JobFileError('{}/{} is not a regular file.'.format(directory, name))
            if info.st_size > limit:
                raise JobFileError('{}/{} is larger than {} bytes.'.format(directory, name, limit))
            with os.fdopen(fd, 'rb') as handle:
                fd = None
                return handle.read()
        finally:
            if fd is not None:
                os.close(fd)
    finally:
        os.close(dfd)


def read_text(directory, name, **kwargs):
    return read(directory, name, **kwargs).decode('utf-8', 'replace')


def _split(path):
    import pathlib
    path = pathlib.Path(path)
    return path.parent, path.name


def read_file(path, limit=64 * 1024 * 1024):
    """``read`` for a full path: the last component is not followed (the directory part is the caller's job
    directory, whose own last component ``read`` refuses to follow too)."""
    return read(*_split(path), limit=limit)


def read_text_file(path, encoding='utf-8', **kwargs):
    return read_file(path, **kwargs).decode(encoding, 'replace')


def sha256_file(path):
    """sha256 of a regular file opened without following a symlink (a job output)."""
    import hashlib
    directory, name = _split(path)
    dfd = _directory(directory)
    try:
        try:
            fd = os.open(name, os.O_RDONLY | _NOFOLLOW, dir_fd=dfd)
        except OSError as exc:
            raise JobFileError('Cannot read {}/{}: {}'.format(directory, name, exc.strerror)) from exc
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise JobFileError('{}/{} is not a regular file.'.format(directory, name))
            digest = hashlib.sha256()
            with os.fdopen(fd, 'rb') as handle:
                fd = None
                for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(chunk)
            return digest.hexdigest()
        finally:
            if fd is not None:
                os.close(fd)
    finally:
        os.close(dfd)
