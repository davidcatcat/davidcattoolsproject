"""#3657: one first-come-first-served line for this user's EC2 test calls.

Every EC2 exact-head test call (``remote_test.run_remote_test``) and every EC2
incident test call (``remote_test.run_incident_remote_test``) made from this
machine passes through one line. The line lives in the per-user llmtool state
directory (``user_state_paths.user_state_dir``) under ``ec2-test-line`` and is
shared by all of this user's processes. Hosted and local test backends do not
use it. The EC2 host lock (exit 75 busy, 76 unsafe) is unchanged.

A waiting call blocks in its own process and goes ahead by itself when it is
first; there is no waker process, daemon or PM action.

Each place is a file ``place-<ticket>.json`` holding the Task (or incident),
head, process ID and arrival time, written with mode 0600 in a 0700
directory. The waiting process holds an exclusive ``flock`` on its place file
for as long as it is in the line. Tickets are taken in arrival order under the
``arrival.lock`` file, and a place file is created and locked before that lock
is released.

Invariants:

1. At most one call from this machine is past the line at a time: a call goes
   ahead only when no place with a lower ticket is still held.
2. A place held by a process that died stops counting at once, without any
   cleanup command: the kernel drops the ``flock`` when the process dies, and a
   place whose lock can be taken does not count (the next waiter removes it).
3. No call waits on a place that arrived after it: a call waits only on lower
   tickets.
4. Leaving the line, normally or by any error or interrupt, releases the
   place (``run_in_line`` removes and unlocks it in ``finally``).
5. A lower place whose file has gone since it was listed belongs to a caller
   that has left and no longer counts, once a second look confirms it. A call's
   own place file that is absent at a look is looked at again at the caller's
   own following polls while it waits; only an absence that lasts until the
   call's turn is unsafe, and the call is then refused instead of running
   without a place.

Bounds: when the first call in line gets a busy answer from EC2 (exit 75 with
no output) it keeps its place and retries every ``BUSY_RETRY_SECONDS`` for no
longer than ``budget`` seconds, which the callers take from the existing SSH
timeout of one remote test: every retry starts strictly before that budget
ends, and no retry starts at or after it. After that the busy result is
returned unchanged. Each send keeps its own unchanged SSH timeout.
Timeout, unreachable and unsafe-lock results are never retried by the line.
A symlinked, foreign-owned or group/other-accessible line directory is
refused with ``LINE_UNSAFE`` before any EC2 call.
"""

import fcntl
import json
import os
import re
import stat
import sys
import threading
import time
from datetime import datetime, timezone

from .user_state_paths import UserStateDirError, user_state_dir

__all__ = (
    'BUSY_RETRY_SECONDS', 'LINE_DIRNAME', 'LINE_UNSAFE', 'POLL_SECONDS',
    'RAN', 'REFUSED', 'SKIPPED', 'STEP_LIST_DIR', 'STEP_OPEN_DIR',
    'STEP_OWN_PLACE', 'LineUnsafe', 'default_line_dir', 'places',
    'run_in_line', 'send_until_free',
)

LINE_DIRNAME = 'ec2-test-line'
ARRIVAL_NAME = 'arrival.lock'
LINE_UNSAFE = 'EC2_TEST_LINE_UNSAFE'
# Fixed short names printed beside the error kind; they carry no path or value.
STEP_LINE_DIR = 'line-dir'
STEP_OPEN_DIR = 'open-dir'
STEP_OPEN_FILE = 'open-file'
STEP_LIST_DIR = 'list-dir'
STEP_OWN_PLACE = 'own-place'
STEP_TAKE_TICKET = 'take-ticket'
STEP_READ_PLACES = 'read-places'
STEP_UNKNOWN = 'unknown'
REFUSED = 'REFUSED'
SKIPPED = 'SKIPPED'
RAN = 'RAN'
BUSY_EXIT = 75
POLL_SECONDS = 0.2
BUSY_RETRY_SECONDS = 30
_PLACE = re.compile(r'place-([0-9]{12})\.json\Z')
_LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_HEAD = re.compile(r'[0-9a-f]{40}\Z')
_TICKET_LIMIT = 10 ** 12 - 1
_PLACE_LIMIT = 4096

# Clock and sleeps, read at call time so tests can replace them.
_monotonic = time.monotonic
_sleep = time.sleep   # busy retry wait
_wait = time.sleep    # waiting for the turn

# Threads of this process take their place one at a time even where flock does
# not serialize two descriptors of one process. The file locks still serialize
# other processes. An entry step that finds an entry briefly absent (or its
# own name already taken) is looked at again a few times before refusing.
_ENTER_LOCK = threading.Lock()
_ENTER_ATTEMPTS = 4
_ENTER_RETRY_STEPS = frozenset((STEP_OPEN_DIR, STEP_OPEN_FILE, STEP_LIST_DIR))


class LineUnsafe(Exception):
    """The line directory or one of its files is not safe to use."""

    code = LINE_UNSAFE

    def __init__(self, cause=None, step=None):
        super().__init__(LINE_UNSAFE)
        self.cause = cause
        self.step = step


def _refusal_line(error):
    """Write one fixed stderr line naming ``error``; carry no path or task data."""
    cause = getattr(error, 'cause', None)
    if not isinstance(cause, BaseException):
        cause = error
    step = getattr(error, 'step', None)
    if not isinstance(step, str):
        step = getattr(cause, 'step', None)
    if not isinstance(step, str):
        step = STEP_UNKNOWN
    try:
        sys.stderr.write('ec2-test-line refused: %s: %s\n' % (
            step, type(cause).__name__))
    except (OSError, ValueError):
        pass


def default_line_dir(env=None, home=None):
    """Return ``<user state dir>/ec2-test-line``; no I/O."""
    env = os.environ if env is None else env
    home = os.path.expanduser('~') if home is None else home
    try:
        return os.path.join(user_state_dir(env, home), LINE_DIRNAME)
    except UserStateDirError as error:
        raise LineUnsafe(error, step=STEP_LINE_DIR) from None


def _owned(info, kind):
    return (kind(info.st_mode) and info.st_uid == os.getuid() and
            not stat.S_IMODE(info.st_mode) & 0o077)


def _open_dir(path):
    """Create if needed and open the line directory; refuse an unsafe one."""
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        if stat.S_ISLNK(os.lstat(path).st_mode):
            raise LineUnsafe(step=STEP_OPEN_DIR)
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        raise LineUnsafe(error, step=STEP_OPEN_DIR) from None
    try:
        try:
            info = os.fstat(fd)
        except OSError as error:
            raise LineUnsafe(error, step=STEP_OPEN_DIR) from None
        if not _owned(info, stat.S_ISDIR):
            raise LineUnsafe(step=STEP_OPEN_DIR)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_file(dir_fd, name, flags):
    """Open one owner-only regular file in the line directory."""
    try:
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dir_fd)
    except OSError as error:
        raise LineUnsafe(error, step=STEP_OPEN_FILE) from None
    try:
        try:
            info = os.fstat(fd)
        except OSError as error:
            raise LineUnsafe(error, step=STEP_OPEN_FILE) from None
        if not _owned(info, stat.S_ISREG) or info.st_nlink != 1:
            raise LineUnsafe(step=STEP_OPEN_FILE)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _names(dir_fd, path):
    """Return ``[(ticket, name)]`` of the place files, in arrival order."""
    try:
        names = os.listdir(dir_fd) if os.listdir in os.supports_fd else os.listdir(path)
    except OSError as error:
        raise LineUnsafe(error, step=STEP_LIST_DIR) from None
    found = []
    for name in names:
        match = _PLACE.fullmatch(name)
        if match:
            found.append((int(match.group(1)), name))
    return sorted(found)


def _held(dir_fd, name, *, remove):
    """True while the place's process holds it, else False.

    A place whose lock can be taken has no living holder; with ``remove`` it
    is deleted. A place that cannot be opened for another reason than being
    gone still counts (fail closed). A file that is absent at this look raises
    ``FileNotFoundError`` so the caller can look again before deciding it left.
    """
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError:
        return True
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
        if remove:
            try:
                os.unlink(name, dir_fd=dir_fd)
            except OSError:
                pass
        return False
    finally:
        os.close(fd)


def _read_counter(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    raw = os.read(fd, 32)
    return int(raw) if re.fullmatch(rb'[0-9]{1,12}', raw) else 0


def _write_counter(fd, ticket):
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, str(ticket).encode('ascii'))


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace(
        '+00:00', 'Z')


class _Place:
    """One held place in the line."""

    def __init__(self, path, dir_fd, ticket, name, fd):
        self.path, self.dir_fd, self.ticket, self.name, self.fd = (
            path, dir_fd, ticket, name, fd)

    def _look(self):
        """One look at this call's own place: its stat, or None when absent."""
        try:
            return os.stat(self.name, dir_fd=self.dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise LineUnsafe(error, step=STEP_OWN_PLACE) from None

    def _still_placed(self):
        """Check this call's own place file is still its own.

        Returns False when the entry is absent at this look; the caller looks
        again at its next poll. Raises when the place has another sign that is
        not a mere absence: another owner, another file in its place, or a
        wrong link count.
        """
        if self.fd is None:
            raise LineUnsafe(step=STEP_OWN_PLACE)
        try:
            held = os.fstat(self.fd)
        except OSError as error:
            raise LineUnsafe(error, step=STEP_OWN_PLACE) from None
        if not _owned(held, stat.S_ISREG) or held.st_nlink != 1:
            raise LineUnsafe(step=STEP_OWN_PLACE)
        named = self._look()
        if named is None:
            return False
        if (named.st_dev, named.st_ino) != (held.st_dev, held.st_ino):
            raise LineUnsafe(step=STEP_OWN_PLACE)
        return True

    def wait_turn(self):
        """Block until no earlier place is held (invariants 1 to 3).

        Returns True when the call had to wait behind an earlier held place,
        False when it was first at once. An earlier place whose file has gone
        has left and does not count.
        """
        waited = False
        while True:
            placed = self._still_placed()
            earlier = [name for ticket, name in _names(self.dir_fd, self.path)
                       if ticket < self.ticket]
            holding = False
            missing = False
            for name in earlier:
                try:
                    if _held(self.dir_fd, name, remove=True):
                        holding = True
                        break
                except FileNotFoundError:
                    missing = True
                    continue
            if not holding and not missing:
                if placed:
                    return waited
                # It is this call's turn, but its own place was absent at this
                # look. Wait the poll it already uses and look once more: only
                # an absence that lasts to the turn is unsafe.
                waited = True
                _wait(POLL_SECONDS)
                if not self._still_placed():
                    raise LineUnsafe(FileNotFoundError(), step=STEP_OWN_PLACE)
                return waited
            # Still behind an earlier place (or a listed place went and must be
            # looked at again): an absent own place is looked at again at the
            # next poll within this same wait.
            waited = True
            _wait(POLL_SECONDS)

    def leave(self):
        """Remove and unlock the place; safe to call more than once."""
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            os.unlink(self.name, dir_fd=self.dir_fd)
        except OSError:
            pass
        finally:
            os.close(fd)
            os.close(self.dir_fd)


def _enter_once(path, label, head):
    """Take the next place in arrival order and return it held."""
    dir_fd = _open_dir(path)
    place = None
    try:
        lock_fd = _open_file(dir_fd, ARRIVAL_NAME, os.O_RDWR | os.O_CREAT)
        try:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            except OSError as error:
                raise LineUnsafe(error, step=STEP_TAKE_TICKET) from None
            try:
                known = [ticket for ticket, _ in _names(dir_fd, path)]
                ticket = max([_read_counter(lock_fd)] + known) + 1
            except OSError as error:
                raise LineUnsafe(error, step=STEP_TAKE_TICKET) from None
            if ticket > _TICKET_LIMIT:
                raise LineUnsafe(step=STEP_TAKE_TICKET)
            name = 'place-%012d.json' % ticket
            fd = _open_file(dir_fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            place = _Place(path, dir_fd, ticket, name, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as error:
                raise LineUnsafe(error, step=STEP_TAKE_TICKET) from None
            record = {
                'ticket': ticket,
                'task': label if type(label) is str and _LABEL.fullmatch(label) else None,
                'head': head if type(head) is str and _HEAD.fullmatch(head) else None,
                'pid': os.getpid(), 'arrived_at': _stamp()}
            try:
                data = json.dumps(record, sort_keys=True, separators=(',', ':')).encode()
                while data:
                    data = data[os.write(fd, data):]
                _write_counter(lock_fd, ticket)
            except OSError as error:
                raise LineUnsafe(error, step=STEP_TAKE_TICKET) from None
        finally:
            os.close(lock_fd)  # closing releases the arrival lock
    except BaseException:
        if place is not None:
            place.leave()
        else:
            os.close(dir_fd)
        raise
    return place


def _enter(path, label, head):
    """Take the next place in arrival order and return it held.

    A place-creation step that finds the line or a name briefly absent (two
    callers raced to the same ticket) is looked at again within the caller's
    own wait; a lasting one refuses as before.
    """
    with _ENTER_LOCK:
        for attempt in range(_ENTER_ATTEMPTS):
            try:
                return _enter_once(path, label, head)
            except LineUnsafe as error:
                transient = (
                    error.step in _ENTER_RETRY_STEPS and
                    isinstance(error.cause, (FileNotFoundError, FileExistsError)))
                if not transient or attempt + 1 == _ENTER_ATTEMPTS:
                    raise
                _wait(POLL_SECONDS)


def places(line_dir=None):
    """Read who holds and who waits: held places in arrival order.

    Each item is the place record (ticket, task, head, pid, arrived_at) plus
    ``state``: ``HOLDING`` for the first held place, ``WAITING`` for the rest.
    Read only; a place whose holder died is left for the next waiter to remove.
    """
    path = default_line_dir() if line_dir is None else line_dir
    try:
        dir_fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise LineUnsafe(error, step=STEP_READ_PLACES) from None
    found = []
    try:
        try:
            info = os.fstat(dir_fd)
        except OSError as error:
            raise LineUnsafe(error, step=STEP_READ_PLACES) from None
        if not _owned(info, stat.S_ISDIR):
            raise LineUnsafe(step=STEP_READ_PLACES)
        for ticket, name in _names(dir_fd, path):
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
            except OSError:
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except OSError:
                    pass
                else:
                    continue  # nobody holds it
                try:
                    record = json.loads(os.read(fd, _PLACE_LIMIT).decode('utf-8'))
                except (OSError, ValueError):
                    record = {'ticket': ticket}
            finally:
                os.close(fd)
            if type(record) is not dict or record.get('ticket') != ticket:
                record = {'ticket': ticket}
            record['state'] = 'WAITING' if found else 'HOLDING'
            found.append(record)
    finally:
        os.close(dir_fd)
    return found


def _busy(result):
    """The EC2 host lock was taken: exit 75 with no output (as remote_test maps it)."""
    stdout = getattr(result, 'stdout', None)
    return (getattr(result, 'returncode', None) == BUSY_EXIT and
            type(stdout) in (bytes, str) and not stdout)


def send_until_free(send, budget):
    """Call ``send()``; while EC2 answers busy, retry for at most ``budget`` seconds.

    Only the busy answer is retried. Any other result is returned at once and
    any exception (timeout, unreachable) propagates unchanged. Every retry
    starts strictly before ``start + budget``, measured on the monotonic clock
    and counting the time the busy answers themselves took: a retry whose
    wait would reach the deadline is not made, and a wait that wakes at or
    after the deadline sends nothing more. Then the last busy result is
    returned unchanged.
    """
    if (type(budget) not in (int, float) or budget != budget or budget < 0 or
            budget == float('inf')):
        budget = 0
    deadline = _monotonic() + budget
    while True:
        result = send()
        if not _busy(result):
            return result
        if _monotonic() + BUSY_RETRY_SECONDS >= deadline:
            return result
        _sleep(BUSY_RETRY_SECONDS)
        if _monotonic() >= deadline:  # a late wake-up starts no send
            return result


def run_in_line(session, *, send, budget, place, recheck=None, line_dir=None):
    """Run ``session`` as the only call past the line; return ``(kind, value)``.

    ``place`` is ``(task, head)``, recorded in the place file. When the call is
    first, ``recheck(waited)`` runs, with ``waited`` True when the call had to
    wait behind an earlier held place (so state read only at admission, such
    as a PR head on GitHub, may have moved); a value other than None means
    the test is no longer needed and is returned as ``(SKIPPED, value)``
    without an EC2 call.
    Otherwise ``(RAN, session(send_line))``, where ``send_line()`` calls
    ``send`` with the busy retry of ``send_until_free``. An unsafe line
    returns ``(REFUSED, LINE_UNSAFE)`` before anything runs. The place is
    released on every exit, including exceptions and interrupts. A refusal
    also writes one line to standard error naming the step and the error kind,
    with no path, user name or task data, so the cause is not lost.
    """
    label, head = place
    try:
        held = _enter(default_line_dir() if line_dir is None else line_dir, label, head)
    except (LineUnsafe, OSError) as error:
        _refusal_line(error)
        return REFUSED, LINE_UNSAFE
    try:
        try:
            waited = held.wait_turn()
        except (LineUnsafe, OSError) as error:  # the wait failed; nothing ran
            _refusal_line(error)
            return REFUSED, LINE_UNSAFE
        if recheck is not None:
            early = recheck(waited)
            if early is not None:
                return SKIPPED, early
        return RAN, session(lambda: send_until_free(send, budget))
    finally:
        held.leave()
