"""Owner-only ``registry.lock`` acquisition for registry access.

A registry writer takes an exclusive lock before reading the registry and
holds it until the commit is finished. A legacy operation takes a shared lock
before reading the registry and holds it until the operation ends.

Every refusal is reported as ``PROJECT_REGISTRY_LOCKED``; no path or value is
included in the error.
"""

from __future__ import annotations

import errno
import math
import os
import stat
import time

try:
    import fcntl
except ImportError:  # pragma: no cover - exercised only off POSIX
    fcntl = None

REGISTRY_LOCK_NAME = "registry.lock"
PROJECT_REGISTRY_LOCKED = "PROJECT_REGISTRY_LOCKED"
DEFAULT_LOCK_TIMEOUT = 1.0

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_POLL_INTERVAL = 0.01
_HAS_DIR_FD = (
    os.name == "posix" and hasattr(os, "O_DIRECTORY") and
    hasattr(os, "O_NOFOLLOW") and hasattr(os, "geteuid")
)
_WAIT_ERRNOS = {
    errno.EACCES,
    errno.EAGAIN,
    getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
    errno.EINTR,
}


class RegistryLockError(Exception):
    """Sanitized registry lock refusal."""

    code = PROJECT_REGISTRY_LOCKED

    def __init__(self):
        super().__init__(PROJECT_REGISTRY_LOCKED)


def _fail():
    raise RegistryLockError()


def _close(fd):
    try:
        os.close(fd)
    except OSError:
        pass


def _current_uid():
    try:
        return os.geteuid()
    except AttributeError:
        _fail()


def _timeout(value):
    if type(value) not in (int, float):
        _fail()
    try:
        result = float(value)
    except OverflowError:
        _fail()
    if not math.isfinite(result) or result < 0:
        _fail()
    return result


def _open_directory(directory, uid):
    try:
        path = os.fspath(directory)
    except TypeError:
        _fail()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC
    try:
        fd = os.open(path, flags)
    except (OSError, TypeError, ValueError, NotImplementedError):
        _fail()
    try:
        info = os.fstat(fd)
    except OSError:
        _close(fd)
        _fail()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or
            stat.S_IMODE(info.st_mode) != 0o700):
        _close(fd)
        _fail()
    return fd


def _open_lock_file(directory_fd, uid):
    flags = (os.O_RDWR | os.O_NOFOLLOW | _CLOEXEC |
             getattr(os, "O_NONBLOCK", 0))
    created = False
    try:
        try:
            fd = os.open(
                REGISTRY_LOCK_NAME,
                flags | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=directory_fd,
            )
            created = True
        except FileExistsError:
            fd = os.open(REGISTRY_LOCK_NAME, flags, dir_fd=directory_fd)
    except (OSError, TypeError, ValueError, NotImplementedError):
        _fail()

    try:
        try:
            if created:
                os.fchmod(fd, 0o600)
            info = os.fstat(fd)
        except (OSError, AttributeError, NotImplementedError):
            _fail()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            _fail()
    except BaseException:
        _close(fd)
        raise
    return fd


def _acquire(fd, shared, timeout):
    operation = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, operation)
            return
        except OSError as exc:
            if exc.errno not in _WAIT_ERRNOS:
                _fail()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _fail()
        try:
            time.sleep(min(_POLL_INTERVAL, remaining))
        except OSError as exc:
            if exc.errno != errno.EINTR:
                _fail()


def _verify_lock_path(directory_fd, lock_fd, uid):
    try:
        opened = os.fstat(lock_fd)
        current = os.stat(
            REGISTRY_LOCK_NAME, dir_fd=directory_fd, follow_symlinks=False
        )
    except OSError:
        _fail()
    if (not stat.S_ISREG(current.st_mode) or current.st_uid != uid or
            stat.S_IMODE(current.st_mode) != 0o600 or current.st_nlink != 1 or
            (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
        _fail()


class RegistryLock:
    """A held registry lock; call ``release`` or use it as a context manager."""

    def __init__(self, fd, shared):
        self._fd = fd
        self.shared = shared
        self._released = False

    @property
    def fd(self):
        return self._fd

    def release(self):
        """Release the lock and close the descriptor. Safe to call twice."""
        if self._released:
            return
        self._released = True
        fd, self._fd = self._fd, -1
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        _close(fd)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.release()
        return False


def acquire_registry_lock(directory, *, shared=False, timeout=DEFAULT_LOCK_TIMEOUT):
    """Acquire ``registry.lock`` in ``directory``.

    ``shared`` is true for a legacy reader and false for a writer. The lock is
    held until the returned object's ``release`` is called. If the lock cannot
    be acquired before ``timeout`` seconds, ``RegistryLockError`` is raised.
    """
    if not _HAS_DIR_FD or fcntl is None:
        _fail()
    timeout = _timeout(timeout)
    uid = _current_uid()
    directory_fd = _open_directory(directory, uid)
    lock_fd = -1
    try:
        lock_fd = _open_lock_file(directory_fd, uid)
        _acquire(lock_fd, shared, timeout)
        _verify_lock_path(directory_fd, lock_fd, uid)
        _close(directory_fd)
        directory_fd = -1
        return RegistryLock(lock_fd, shared)
    except BaseException:
        if lock_fd >= 0:
            _close(lock_fd)
        raise
    finally:
        if directory_fd >= 0:
            _close(directory_fd)
