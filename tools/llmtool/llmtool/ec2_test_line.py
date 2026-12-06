"""Per-user FCFS waiting line for EC2 exact-head and incident remote tests (#3657).

All EC2 remote-test calls from this Mac pass through one first-come-first-served
line in the per-user llmtool state directory. A waiting call blocks in its own
process and proceeds when it is first; no waker process or daemon is used.

Invariants:
1. At most one call from this Mac is past the line at a time (``holder.lock``).
2. A place held by a dead process stops counting at once without cleanup
   (kernel releases ``flock`` on the process's ``.place`` fd on exit/kill).
3. No call waits on a place that arrived after it (monotonic ``seq`` assigned
   under ``line.lock``; a waiter only waits on ``seq < my_seq``).
4. Leaving the line, normally or by any error/interrupt, releases the place.
"""

import contextlib
import fcntl
import json
import os
import re
import stat
import time
from datetime import datetime, timezone
from pathlib import Path

from .errors import LLMToolError
from .user_state_paths import user_state_dir

EC2_TEST_LINE_UNSAFE = 'EC2_TEST_LINE_UNSAFE'
_PLACE_RE = re.compile(r'([0-9]{16})\.place\Z')
_DEFAULT_POLL_INTERVAL = 0.02
_DEFAULT_BUSY_POLL_INTERVAL = 1.0


class Ec2TestLineError(LLMToolError):
    """Raised when the EC2 test line directory or lock files are unsafe."""

    code = EC2_TEST_LINE_UNSAFE


def default_line_dir(env=None, home=None):
    """Return the default per-user EC2 test line directory path."""
    base = user_state_dir(
        os.environ if env is None else env,
        str(Path.home()) if home is None else str(home),
    )
    return Path(base) / 'ec2-test-line'


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _validate_line_dir(path):
    """Refuse a symlinked, non-directory, foreign-owned or group/world-accessible dir."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise Ec2TestLineError(f'{EC2_TEST_LINE_UNSAFE}: {exc}') from None
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or
            info.st_uid != os.getuid() or (stat.S_IMODE(info.st_mode) & 0o077) != 0):
        raise Ec2TestLineError(EC2_TEST_LINE_UNSAFE)


def _ensure_safe_line_dir(line_dir):
    path = Path(line_dir)
    if not os.path.lexists(path):
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise Ec2TestLineError(f'{EC2_TEST_LINE_UNSAFE}: {exc}') from None
    _validate_line_dir(path)
    return path


def _open_regular_owned(path, *, create_flags=os.O_RDWR | os.O_CREAT):
    flags = create_flags | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags, 0o600)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise Ec2TestLineError(f'{EC2_TEST_LINE_UNSAFE}: {exc}') from None
    try:
        info = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        raise Ec2TestLineError(f'{EC2_TEST_LINE_UNSAFE}: {exc}') from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
            stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        os.close(fd)
        raise Ec2TestLineError(EC2_TEST_LINE_UNSAFE)
    return fd


def _write_fd_bytes(fd, data):
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    view = memoryview(data)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


def _place_payload(*, seq, task_id, head, state, arrived_at):
    doc = {
        'seq': seq,
        'task_id': task_id,
        'head': head,
        'pid': os.getpid(),
        'arrived_at': arrived_at,
        'state': state,
    }
    return json.dumps(doc, separators=(',', ':'), sort_keys=True).encode('utf-8')


def _scan_places(line_dir):
    places = []
    for entry in os.scandir(line_dir):
        match = _PLACE_RE.fullmatch(entry.name)
        if match:
            places.append((int(match.group(1)), Path(entry.path)))
    places.sort(key=lambda item: item[0])
    return places


def _next_seq(line_dir, existing_places):
    seq_path = line_dir / 'line.seq'
    seq_fd = _open_regular_owned(seq_path)
    try:
        raw = os.read(seq_fd, 64).decode('ascii', 'replace').strip()
        stored = int(raw) if raw.isdigit() else 0
        max_existing = existing_places[-1][0] if existing_places else 0
        next_val = max(stored, max_existing) + 1
        _write_fd_bytes(seq_fd, f'{next_val}\n'.encode('ascii'))
        return next_val
    finally:
        os.close(seq_fd)


def _try_reap_dead_place(earlier_path):
    """Return True if earlier_path is gone or dead (and reaped), False if live."""
    try:
        p_fd = _open_regular_owned(earlier_path, create_flags=os.O_RDWR)
    except FileNotFoundError:
        return True
    try:
        try:
            fcntl.flock(p_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        # Acquired LOCK_EX: owner process died without unlinking.
        try:
            fd_info = os.fstat(p_fd)
            path_info = os.lstat(earlier_path)
            if fd_info.st_dev == path_info.st_dev and fd_info.st_ino == path_info.st_ino:
                os.unlink(earlier_path)
        except FileNotFoundError:
            pass
        return True
    finally:
        os.close(p_fd)


def read_line_status(line_dir=None):
    """Return ordered list of current place dicts (who holds and who waits)."""
    path = default_line_dir() if line_dir is None else Path(line_dir)
    if not os.path.lexists(path):
        return []
    _validate_line_dir(path)
    entries = []
    for _, place_path in _scan_places(path):
        try:
            fd = _open_regular_owned(place_path, create_flags=os.O_RDONLY)
        except FileNotFoundError:
            continue
        try:
            raw = os.read(fd, 4096)
            doc = json.loads(raw.decode('utf-8'))
            if isinstance(doc, dict):
                entries.append(doc)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        finally:
            os.close(fd)
    return entries


@contextlib.contextmanager
def enter_ec2_test_line(*, task_id, head, line_dir=None, poll_interval=_DEFAULT_POLL_INTERVAL):
    """Enter the FCFS EC2 test line, block until first, and always release on exit."""
    resolved_dir = _ensure_safe_line_dir(default_line_dir() if line_dir is None else line_dir)
    arrived_at = _utc_now()

    lock_fd = _open_regular_owned(resolved_dir / 'line.lock')
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        existing = _scan_places(resolved_dir)
        my_seq = _next_seq(resolved_dir, existing)
        place_path = resolved_dir / f'{my_seq:016d}.place'
        place_fd = _open_regular_owned(
            place_path, create_flags=os.O_RDWR | os.O_CREAT | os.O_EXCL)
        try:
            fcntl.flock(place_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _write_fd_bytes(
                place_fd,
                _place_payload(
                    seq=my_seq, task_id=task_id, head=head,
                    state='WAITING', arrived_at=arrived_at,
                ),
            )
        except BaseException:
            try:
                os.unlink(place_path)
            except FileNotFoundError:
                pass
            os.close(place_fd)
            raise
    finally:
        os.close(lock_fd)

    holder_fd = None
    try:
        while True:
            blocked = False
            for seq, earlier_path in _scan_places(resolved_dir):
                if seq >= my_seq:
                    break
                if not _try_reap_dead_place(earlier_path):
                    blocked = True
                    break
            if blocked:
                time.sleep(poll_interval)
                continue
            candidate_fd = _open_regular_owned(resolved_dir / 'holder.lock')
            try:
                fcntl.flock(candidate_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(candidate_fd)
                time.sleep(poll_interval)
                continue
            holder_fd = candidate_fd
            _write_fd_bytes(
                place_fd,
                _place_payload(
                    seq=my_seq, task_id=task_id, head=head,
                    state='HOLDING', arrived_at=arrived_at,
                ),
            )
            break
        yield
    finally:
        try:
            os.unlink(place_path)
        except FileNotFoundError:
            pass
        if holder_fd is not None:
            os.close(holder_fd)
        os.close(place_fd)


def run_with_busy_retry(call, *, busy_budget_seconds,
                        poll_interval=_DEFAULT_BUSY_POLL_INTERVAL,
                        monotonic=time.monotonic, sleep=time.sleep):
    """Retry EC2 busy (returncode == 75 with empty stdout) within busy_budget_seconds.

    Timeout, unreachable, unsafe-lock (76), SSH_FAILED and receipt results
    are returned immediately without retrying.
    """
    deadline = monotonic() + max(0.0, float(busy_budget_seconds))
    while True:
        result = call()
        stdout = result.stdout if type(result.stdout) is bytes else str(result.stdout).encode()
        if not (result.returncode == 75 and not stdout):
            return result
        remaining = deadline - monotonic()
        if remaining <= 0:
            return result
        sleep(min(poll_interval, remaining))
