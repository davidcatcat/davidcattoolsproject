"""One local stop channel per live Developer connection (#5188).

Only the delegate owns the exclusive lock. Each publication replaces the
inode, even for another attempt of the same assignment. A requester opens
once and uses that descriptor for both request and reply. It never follows
a replacement or addresses a process.
"""

from contextlib import contextmanager, suppress
from contextvars import ContextVar
import fcntl
from functools import wraps
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time

STOPPED = 'REMOTE_RUN_STOPPED_BY_PM'
LOCAL_STOPPED = 'LOCAL_RUN_STOPPED_BY_PM'
LOCAL_UNCONFIRMED = 'LOCAL_PROCESS_CLEANUP_UNCONFIRMED'
REQUESTED = 'PM_STOP_REQUESTED'
NO_RUN = 'STOP_RUN_NOT_ACTIVE'
UNSUPPORTED = 'STOP_RUN_UNSUPPORTED_PLACE'
UNPROVEN = 'STOP_RUN_UNPROVEN'
ENDING = 'STOP_RUN_ENDING'
WAIT_SECONDS = 20
_current = ContextVar('developer_run_stop', default=None)


def _path(root, task_id, assignment):
    key = hashlib.sha256(f'{task_id}\0{assignment}'.encode()).hexdigest()
    return Path(root) / ('.developer-run-' + key)


class Run:
    def __init__(self):
        self.path = None
        self.fd = None
        self.requested = False
        self.process_ended = False
        self.proven = False
        self.local = False

    def bind(self, store, task_id, developer):
        root = getattr(store, 'root', None)
        if isinstance(root, (str, Path)):
            self.path = _path(root, task_id, developer['assignment_id'])

    def poll(self):
        with suppress(OSError):
            if self.fd is not None and os.pread(self.fd, 1, 1) == b'S':
                self.requested = True
        return self.requested

    def _publish(self, remote):
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix='.run-')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # L includes older local delegates which cannot honor a request.
            marker = b'R' if remote else (b'M' if self.local else b'L')
            if os.write(fd, marker) != 1:
                return
            os.replace(name, self.path)
            self.fd = fd
        finally:
            if self.fd is None:
                with suppress(OSError):
                    os.close(fd)
                with suppress(OSError):
                    Path(name).unlink(missing_ok=True)

    def close(self):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            with suppress(OSError):
                os.close(fd)

    @contextmanager
    def active(self, *, remote):
        # Only channel I/O is optional. Never catch or retry the delegate.
        if self.path is not None:
            with suppress(OSError):
                self._publish(remote)
        try:
            yield
        finally:
            if self.fd is not None:
                with suppress(OSError):
                    self.path.unlink(missing_ok=True)
                # A stop racing the last frame still vetoes collection.
                if remote:
                    self.poll()
                if not self.requested:
                    self.close()

    def reply(self):
        if self.fd is not None:
            try:
                os.pwrite(self.fd, b'P' if self.proven else b'U', 2)
            except OSError:
                # The Task write already landed. Closing without a reply
                # leaves the caller unconfirmed and must not change the Task.
                pass


def supervised(delegate):
    @wraps(delegate)
    def invoke(*args, **kwargs):
        run = Run()
        previous = _current.set(run)
        try:
            return delegate(*args, **kwargs)
        finally:
            _current.reset(previous)
            run.close()
    return invoke


def current():
    return _current.get()


class LocalStop(BaseException):
    """Unwind through adapter cleanup without becoming a provider failure."""


def stoppable_call(store, task_id, developer, call, *args, **kwargs):
    run = current()
    run.bind(store, task_id, developer)
    run.local = True
    try:
        return local_call(call, *args, **kwargs)
    finally:
        run.local = False


def local_channel():
    run = current()
    return run if run and run.local and run.fd is not None else None


def check_local(run, process=None):
    if run is None or not run.poll():
        return
    # Only check for a natural exit once a request arrives. A live child
    # remains unreaped so the lifecycle still owns its process group.
    if process is not None and process.poll() is not None:
        run.requested = False
        return
    raise LocalStop()


def wait_local(run, process, deadline):
    """Keep listening after both pipes reach EOF, within the original budget."""
    while True:
        check_local(run, process)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(process.args, 0)
        if run is None:
            return process.wait(timeout=remaining)
        try:
            return process.wait(timeout=min(remaining, 0.1))
        except subprocess.TimeoutExpired:
            # A request can land during the last slice of the wait.
            continue


def local_call(call, *args, **kwargs):
    run = current()
    if run is None:
        return call(*args, **kwargs)
    with run.active(remote=False):
        return call(*args, **kwargs)


def unsupported_place(store, task_id, developer):
    run = Run()
    run.bind(store, task_id, developer)
    return run.active(remote=False)


def unsupported_call(store, task_id, developer, call, *args, **kwargs):
    with unsupported_place(store, task_id, developer):
        return call(*args, **kwargs)


def _live(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    fcntl.flock(fd, fcntl.LOCK_UN)
    return False


def request(store, task_id, owner):
    from . import pm_caller

    record = store.get(task_id)
    if record.get('pm_session_id') != owner:
        return pm_caller.NOT_TASK_OWNER
    dev = record.get('developer') or {}
    if dev.get('state') != 'DEVELOPER_DISPATCHING' or not dev.get('assignment_id'):
        return NO_RUN
    if getattr(store, 'root', None) is None:
        return NO_RUN
    path = _path(store.root, task_id, dev['assignment_id'])
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return NO_RUN
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or not _live(fd)):
            return NO_RUN
        profile = dev.get('provider_profile')
        marker = os.pread(fd, 1, 0)
        if marker == b'M' and profile in ('agy', 'codex'):
            stopped = LOCAL_STOPPED
        elif marker == b'R' and profile in ('claude', 'opencode'):
            stopped = STOPPED
        else:
            return UNSUPPORTED
        os.pwrite(fd, b'S', 1)
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            live = _live(fd)
            answer = os.pread(fd, 1, 2)
            if answer == b'P':
                return stopped
            if answer == b'U' or not live:
                return UNPROVEN
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ENDING
            time.sleep(min(0.1, remaining))
    finally:
        os.close(fd)


def is_stop(dev):
    if (type(dev) is not dict
            or dev.get('state') != 'DEVELOPER_OUTCOME_UNKNOWN'
            or dev.get('artifact') is not None or dev.get('changed_files')):
        return False
    execution = dev.get('execution')
    if type(execution) is not dict:
        return False
    if dev.get('provider_profile') in ('agy', 'codex'):
        if dev.get('error_code') == LOCAL_STOPPED:
            return execution.get('cleanup_status') == 'CONFIRMED'
        return (dev.get('error_code') == LOCAL_UNCONFIRMED
                and dev.get('error_cause') == REQUESTED)
    if dev.get('provider_profile') not in ('claude', 'opencode'):
        return False
    if dev.get('error_code') == STOPPED:
        return execution.get('cleanup_status') == 'CONFIRMED'
    return (dev.get('error_code') in ('REMOTE_PROCESS_CLEANUP_UNCONFIRMED',
                                      'REMOTE_REMOVAL_UNCONFIRMED')
            and dev.get('error_cause') == REQUESTED)
