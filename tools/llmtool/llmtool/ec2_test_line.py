"""#3657: one first-come-first-served line for the EC2 test calls of this user.

Every EC2 exact-head test call (``remote_test.run_remote_test``) and every EC2
incident test call (``remote_test.run_incident_remote_test``) made from this
host waits here before its SSH session. The line lives in the per-user llmtool
state directory (``user_state_paths.user_state_dir``) under ``ec2-test-line``
and is shared by all of this user's processes. Hosted and local runs do not
use it. The EC2 host lock is unchanged; this line only orders this host's
callers, so they stop racing each other for that lock.

Each waiting call owns one place file, ``place-<20-digit number>.json``. The
number is one more than the highest place file present, taken under a short
exclusive ``flock`` on ``line.lock``. The owner holds an exclusive ``flock`` on
its place file for as long as it is in the line; the kernel drops that lock
when the owner exits or dies. A waiting call polls, under ``line.lock``, the
place files numbered below its own; a place whose lock nobody holds is dead,
is removed and stops counting. The call proceeds when no live place is ahead
of it, and keeps its place until it leaves. Invariants:

1. at most one call of this user on this host is past the line at a time;
2. a place whose process died stops counting at once, with no cleanup command;
3. no call waits on a place that arrived after it;
4. leaving the line, normally or by any error or interrupt, releases the place.

A place file holds only the Task (or incident) id, the head SHA, the process
id and the arrival time. The directory is created ``0700`` and every file
``0600``; a symlinked, foreign-owned or group/other-accessible directory or
file is refused with ``EC2_LINE_UNSAFE`` and no EC2 call is made.

``call`` is the one entry point the two remote-test call sites use. When the
call's turn comes it first asks ``recheck`` whether the run is still needed;
a non-None reply leaves the line with no EC2 call (``Left``). A busy answer
from the EC2 host lock (exit 75, no output) is retried while the call keeps
its place. The SSH timeout of that call (one full remote-test time budget)
bounds all attempts together: each retry is given only the time left of it,
so the call is past the line for at most that budget; after that the busy
result is returned unchanged. Other
results and errors are returned or raised unchanged and never retried here.
"""

import fcntl
import json
import os
import re
import stat
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from .errors import LLMToolError
from .user_state_paths import UserStateDirError, user_state_dir

__all__ = (
    'BUSY_RETRY_SECONDS', 'EC2_LINE_UNSAFE', 'LINE_DIRNAME', 'Left', 'Line',
    'LineUnsafe', 'POLL_SECONDS', 'REMOTE_BUSY_EXIT', 'call', 'default_line',
    'line_dir',
)

LINE_DIRNAME = 'ec2-test-line'
EC2_LINE_UNSAFE = 'EC2_LINE_UNSAFE'
POLL_SECONDS = 1.0
BUSY_RETRY_SECONDS = 30.0
REMOTE_BUSY_EXIT = 75
_LOCK_NAME = 'line.lock'
_PLACE = re.compile(r'place-([0-9]{20})\.json\Z')
_LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_HEAD = re.compile(r'[0-9a-f]{40}\Z')
_RECORD_LIMIT = 4096
_O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_O_CLOEXEC = getattr(os, 'O_CLOEXEC', 0)
_O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)


class LineUnsafe(LLMToolError):
    """The line directory or one of its files cannot be used safely."""

    code = EC2_LINE_UNSAFE

    def __init__(self):
        super().__init__(EC2_LINE_UNSAFE)


class Left(Exception):
    """The call left the line at its turn without an EC2 call."""

    def __init__(self, reply):
        super().__init__('EC2_LINE_LEFT')
        self.reply = reply


def line_dir(env=None, home=None):
    """Return the line directory under the per-user llmtool state directory."""
    env = os.environ if env is None else env
    home = os.path.expanduser('~') if home is None else home
    try:
        base = user_state_dir(env, home)
    except UserStateDirError:
        raise LineUnsafe() from None
    return os.path.join(base, LINE_DIRNAME)


def default_line():
    """The line every EC2 remote-test call of this user passes through."""
    return Line(line_dir())


def _private(st, kind):
    return (kind(st.st_mode) and st.st_uid == os.geteuid() and
            not st.st_mode & 0o077)


def _open_file(dfd, name, flags):
    """Open one line file below ``dfd``; refuse a link or a foreign file."""
    fd = os.open(name, flags | _O_NOFOLLOW | _O_CLOEXEC, 0o600, dir_fd=dfd)
    try:
        if not _private(os.fstat(fd), stat.S_ISREG):
            raise LineUnsafe()
    except BaseException:
        os.close(fd)
        raise
    return fd


def _name(number):
    return 'place-%020d.json' % number


def _record(task, head):
    stamp = datetime.now(timezone.utc).isoformat(timespec='microseconds')
    return json.dumps({
        'task': task if type(task) is str and _LABEL.fullmatch(task) else None,
        'head': head if type(head) is str and _HEAD.fullmatch(head) else None,
        'pid': os.getpid(),
        'arrived_at': stamp.replace('+00:00', 'Z'),
    }, sort_keys=True, separators=(',', ':')).encode('ascii')


class Line:
    """One line in ``directory``; ``sleep`` and ``clock`` are injectable."""

    def __init__(self, directory, *, poll_seconds=POLL_SECONDS,
                 busy_retry_seconds=BUSY_RETRY_SECONDS, sleep=time.sleep,
                 clock=time.monotonic):
        self.directory = os.fspath(directory)
        self.poll_seconds = poll_seconds
        self.busy_retry_seconds = busy_retry_seconds
        self.sleep = sleep
        self.clock = clock

    def _open_dir(self):
        try:
            os.makedirs(os.path.dirname(self.directory), mode=0o700, exist_ok=True)
            try:
                os.mkdir(self.directory, 0o700)
            except FileExistsError:
                pass
            before = os.lstat(self.directory)
            if not _private(before, stat.S_ISDIR):
                raise LineUnsafe()
            dfd = os.open(self.directory,
                          os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
        except OSError:
            raise LineUnsafe() from None
        try:
            after = os.fstat(dfd)
            if (not _private(after, stat.S_ISDIR) or
                    (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)):
                raise LineUnsafe()
        except BaseException:
            os.close(dfd)
            raise
        return dfd

    @contextmanager
    def _locked(self, dfd):
        fd = _open_file(dfd, _LOCK_NAME, os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _numbers(dfd):
        found = []
        for entry in os.listdir(dfd):
            match = _PLACE.fullmatch(entry)
            if match:
                found.append(int(match.group(1)))
        return sorted(found)

    @staticmethod
    def _alive(dfd, number):
        """True while some process holds this place; a dead place is removed."""
        try:
            fd = _open_file(dfd, _name(number), os.O_RDONLY)
        except FileNotFoundError:
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            try:
                os.unlink(_name(number), dir_fd=dfd)
            except FileNotFoundError:
                pass
            return False
        finally:
            os.close(fd)

    @contextmanager
    def place(self, *, task, head):
        """Take the next place, wait until it is first, and hold it in the body.

        The body receives True when a live place was ahead of this one at
        some point, so the call really waited for its turn.
        """
        dfd = self._open_dir()
        fd = None
        waited = False
        try:
            try:
                with self._locked(dfd):
                    numbers = self._numbers(dfd)
                    mine = numbers[-1] + 1 if numbers else 1
                    fd = _open_file(dfd, _name(mine),
                                    os.O_RDWR | os.O_CREAT | os.O_EXCL)
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    os.write(fd, _record(task, head))
                while True:
                    with self._locked(dfd):
                        ahead = [number for number in self._numbers(dfd)
                                 if number < mine and self._alive(dfd, number)]
                    if not ahead:
                        break
                    waited = True
                    self.sleep(self.poll_seconds)
            except OSError:
                raise LineUnsafe() from None
            yield waited
        finally:
            self._release(dfd, fd, mine if fd is not None else None)

    def _release(self, dfd, fd, number):
        try:
            if fd is not None:
                try:
                    with self._locked(dfd):
                        os.unlink(_name(number), dir_fd=dfd)
                except (OSError, LineUnsafe):
                    pass  # closing fd below still frees the place
        finally:
            try:
                if fd is not None:
                    os.close(fd)
            finally:
                os.close(dfd)

    def snapshot(self):
        """Return the live places in line order; the first one holds the turn."""
        dfd = self._open_dir()
        rows = []
        try:
            with self._locked(dfd):
                for number in self._numbers(dfd):
                    if not self._alive(dfd, number):
                        continue
                    fd = _open_file(dfd, _name(number), os.O_RDONLY)
                    try:
                        raw = os.read(fd, _RECORD_LIMIT)
                    finally:
                        os.close(fd)
                    try:
                        row = json.loads(raw.decode('ascii'))
                    except ValueError:
                        row = {}
                    rows.append({'place': number,
                                 'state': 'WAITING' if rows else 'HOLDING',
                                 **{key: row.get(key) for key in
                                    ('task', 'head', 'pid', 'arrived_at')}})
        except OSError:
            raise LineUnsafe() from None
        finally:
            os.close(dfd)
        return rows


def _busy(result):
    """The same busy test as the remote-test call sites: exit 75, no output."""
    try:
        out = result.stdout if type(result.stdout) is bytes else str(result.stdout).encode()
        return result.returncode == REMOTE_BUSY_EXIT and not out
    except AttributeError:
        return False


def call(transport, argv, script, timeout, *, task, head, recheck=None, line=None):
    """Run ``transport(argv, script, timeout)`` once this call is first in line.

    ``recheck(waited)`` runs at the turn; ``waited`` is True when another
    place was ahead of this call, so checks that read GitHub again need run
    only then. A non-None reply raises ``Left(reply)`` with no EC2 call. A
    busy answer is retried every ``busy_retry_seconds`` while the call keeps
    its place. ``timeout`` (the SSH timeout, one full
    remote-test time budget) bounds all attempts together: the first attempt
    gets the whole of it, as on main; each retry gets only what is left of it
    and none starts once it would be used up, so the call never stays past the
    line longer than ``timeout``. After that the last result is returned
    unchanged. ``LineUnsafe`` means no EC2 call was made.
    """
    line = default_line() if line is None else line
    with line.place(task=task, head=head) as waited:
        if recheck is not None:
            reply = recheck(waited)
            if reply is not None:
                raise Left(reply)
        deadline = line.clock() + timeout
        budget = timeout
        while True:
            result = transport(argv, script, budget)
            if (not _busy(result) or
                    line.clock() + line.busy_retry_seconds >= deadline):
                return result
            line.sleep(line.busy_retry_seconds)
            budget = deadline - line.clock()
            if budget <= 0:
                return result
