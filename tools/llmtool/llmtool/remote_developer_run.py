"""Perform one complete remote Developer run using the #3718 primitives."""

from __future__ import annotations

from collections.abc import Mapping
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Sequence

from . import claude_run_commands
from . import developer_run_stop
from . import remote_run_dir
from . import remote_run_process
from . import remote_run_result
from . import remote_run_test_request
from . import remote_sandbox_evidence
from .developer_routes.base import MAX_STDERR_BYTES, MAX_STDOUT_BYTES, RouteError

REMOTE_RUN_ACCEPTED = 'REMOTE_RUN_ACCEPTED'
REMOTE_HOST_ENTRY_INVALID = 'REMOTE_HOST_ENTRY_INVALID'
REMOTE_ACCOUNT_MISSING = 'REMOTE_ACCOUNT_MISSING'
REMOTE_ARGUMENT_INVALID = 'REMOTE_ARGUMENT_INVALID'
REMOTE_HOST_BUSY = 'REMOTE_HOST_BUSY'
REMOTE_RUN_TIMEOUT = 'REMOTE_RUN_TIMEOUT'
REMOTE_CALLER_FAILED = 'REMOTE_CALLER_FAILED'
REMOTE_APPLY_FAILED = 'REMOTE_APPLY_FAILED'
REMOTE_REMOVAL_UNCONFIRMED = 'REMOTE_REMOVAL_UNCONFIRMED'
REMOTE_PROCESS_CLEANUP_UNCONFIRMED = 'REMOTE_PROCESS_CLEANUP_UNCONFIRMED'
REMOTE_HOST_HELD = 'REMOTE_HOST_HELD'
# #4200: the history extract written into the run directory was changed,
# removed or added to by the run.
REMOTE_HISTORY_CHANGED = 'REMOTE_HISTORY_CHANGED'
# #4202: the host's probe did not prove a point the run required; the host
# started nothing. Not a code for which another place is tried.
REMOTE_BOUNDARY_UNPROVED = remote_run_process.REMOTE_BOUNDARY_UNPROVED

HISTORY_DIR = remote_run_dir.HISTORY_DIR
HISTORY_FILES = remote_run_dir.HISTORY_FILES
HISTORY_MAX_BYTES = remote_run_dir.HISTORY_MAX_BYTES

LAUNCH_STATE_LAUNCHED = remote_run_process.LAUNCH_STATE_LAUNCHED
LAUNCH_STATE_NOT_LAUNCHED = remote_run_process.LAUNCH_STATE_NOT_LAUNCHED
LAUNCH_STATE_UNCERTAIN = remote_run_process.LAUNCH_STATE_UNCERTAIN

# #4139: the result key that carries the sandbox evidence the supervisor
# received from the host's probe, for a Claude or OpenCode run only.
SANDBOX_EVIDENCE_KEY = 'sandbox_evidence'
_SANDBOX_EVIDENCE_CLIS = ('claude', 'opencode')
# #4950: the result key of a run whose directory was prepared with a practice
# repository. It holds only True and has the name of the Task record's field.
PRACTICE_KEY = claude_run_commands.PRACTICE_FIELD


def received_sandbox_evidence(value: Any) -> dict[str, Any] | None:
    """A fresh copy of ``value`` when it is evidence exactly as parsed, else None.

    The value is re-read through remote_sandbox_evidence.parse_evidence, so
    only the four points as True or False and the digest pass; nothing else is
    kept. Never raises.
    """
    if type(value) is not dict:
        return None
    try:
        raw = json.dumps(value, ensure_ascii=True, sort_keys=True,
                         separators=(',', ':')).encode('ascii')
        parsed = remote_sandbox_evidence.parse_evidence(raw)
    except Exception:
        return None
    return parsed if parsed == value else None

_HOST_CHECK_TIMEOUT_SECONDS = 30
_HOST_CHECK_ANSWER_LIMIT = 4096
# #5188: after a lost connection of a started run, wait briefly for the host's
# own cleanup to finish and record termination (or for a host restart), so a
# run whose cleanup takes a moment longer is not left unconfirmed and held.
_CLEANUP_CONFIRMATION_WAIT_SECONDS = 15.0
_CLEANUP_CONFIRMATION_POLL_SECONDS = 1.0
# #3718: bound every host call by SSH's own liveness options, so a peer that
# stops answering without closing ends the call well before the run's limit.
# ConnectTimeout is the remote test route's default; ServerAliveInterval with
# ServerAliveCountMax asks sshd for an answer every 15 s and ends the call
# after three unanswered probes (about 45 s), while a live but quiet run keeps
# answering them. The same values are used by the run, its directory calls and
# the doctor, so a host entry that uses the user's SSH configuration gets them
# too.
_SSH_LIVENESS_OPTIONS = (
    '-o', 'ConnectTimeout=10',
    '-o', 'ServerAliveInterval=15',
    '-o', 'ServerAliveCountMax=3',
)
_RUN_DIR_NAME_RE = re.compile(r'/llmtool-run-dir\.([0-9a-f]{32})/files\Z')

_HOST_HOLD_CHECK_SCRIPT = r'''import json, os, stat, sys

def _valid_boot_id(value):
    return (
        type(value) is str and
        1 <= len(value) <= 128 and
        all(0x21 <= ord(ch) <= 0x7e for ch in value)
    )

def _read_boot_id():
    try:
        with open('/proc/sys/kernel/random/boot_id', 'r', encoding='utf-8', errors='strict') as fh:
            value = fh.read().strip()
    except OSError:
        return None
    return value if _valid_boot_id(value) else None

def _read_json_file(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, 'LAUNCH_RECORD_ABSENT'
    except OSError:
        return None, 'LAUNCH_RECORD_UNREADABLE'
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 4096:
            return None, 'LAUNCH_RECORD_INVALID'
        raw = os.read(fd, 4097)
    except OSError:
        return None, 'LAUNCH_RECORD_UNREADABLE'
    finally:
        os.close(fd)
    if len(raw) > 4096:
        return None, 'LAUNCH_RECORD_INVALID'
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError):
        return None, 'LAUNCH_RECORD_INVALID'
    if type(data) is not dict:
        return None, 'LAUNCH_RECORD_INVALID'
    return data, None

def _has_confirmed_termination(record_path, recorded_boot_id):
    term_data, err = _read_json_file(record_path + '.terminated')
    if err is not None or term_data is None:
        return False
    return (
        set(term_data) == {'terminated', 'boot_id'} and
        term_data.get('terminated') is True and
        term_data.get('boot_id') == recorded_boot_id
    )

def _evaluate_existing_record(record_path, data):
    decision = data.get('decision')
    if decision == 'cancel' and set(data) == {'decision'}:
        return {'ok': True, 'state': 'CANCELLED'}
    if decision != 'launch' or set(data) != {'decision', 'boot_id'}:
        return {'ok': False, 'code': 'LAUNCH_RECORD_INVALID'}
    recorded_boot_id = data.get('boot_id')
    if not _valid_boot_id(recorded_boot_id):
        return {'ok': False, 'code': 'LAUNCH_RECORD_INVALID'}
    if _has_confirmed_termination(record_path, recorded_boot_id):
        return {'ok': True, 'state': 'TERMINATED'}
    current_boot_id = _read_boot_id()
    if current_boot_id is None:
        return {'ok': False, 'code': 'BOOT_ID_UNAVAILABLE'}
    if current_boot_id == recorded_boot_id:
        return {'ok': True, 'state': 'SAME_BOOT'}
    return {'ok': True, 'state': 'REBOOTED'}

def main():
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        return {'ok': False, 'code': 'ROOT_REFUSED'}
    if len(sys.argv) != 2 or not sys.argv[1]:
        return {'ok': False, 'code': 'ARGUMENT_INVALID'}
    record_path = sys.argv[1]

    data, err = _read_json_file(record_path)
    if err == 'LAUNCH_RECORD_ABSENT':
        return {'ok': True, 'state': 'RECORD_ABSENT'}
    if err is not None:
        return {'ok': False, 'code': err}
    return _evaluate_existing_record(record_path, data)

try:
    reply = main()
except Exception:
    reply = {'ok': False, 'code': 'HOLD_CHECK_FAILED'}
sys.stdout.write(json.dumps(reply, separators=(',', ':'), sort_keys=True))
sys.stdout.flush()
'''

_HOST_CANCEL_CLAIM_SCRIPT = r'''import json, os, stat, sys, tempfile

def _valid_boot_id(value):
    return (
        type(value) is str and
        1 <= len(value) <= 128 and
        all(0x21 <= ord(ch) <= 0x7e for ch in value)
    )

def _read_json_file(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, 'LAUNCH_RECORD_ABSENT'
    except OSError:
        return None, 'LAUNCH_RECORD_UNREADABLE'
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 4096:
            return None, 'LAUNCH_RECORD_INVALID'
        raw = os.read(fd, 4097)
    except OSError:
        return None, 'LAUNCH_RECORD_UNREADABLE'
    finally:
        os.close(fd)
    if len(raw) > 4096:
        return None, 'LAUNCH_RECORD_INVALID'
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError):
        return None, 'LAUNCH_RECORD_INVALID'
    if type(data) is not dict:
        return None, 'LAUNCH_RECORD_INVALID'
    return data, None

def _exclusive_create_cancel(record_path):
    parent = os.path.dirname(record_path) or '/'
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix='.llmtool-cancel-')
    try:
        try:
            handle = os.fdopen(fd, 'w', encoding='utf-8')
        except BaseException:
            os.close(fd)
            raise
        with handle:
            json.dump({'decision': 'cancel'}, handle, separators=(',', ':'), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        try:
            os.link(tmp_path, record_path)
            return True
        except FileExistsError:
            return False
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

def main():
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        return {'ok': False, 'code': 'ROOT_REFUSED'}
    if len(sys.argv) != 2 or not sys.argv[1]:
        return {'ok': False, 'code': 'ARGUMENT_INVALID'}
    record_path = sys.argv[1]

    try:
        created_cancel = _exclusive_create_cancel(record_path)
    except OSError:
        return {'ok': False, 'code': 'CANCEL_CREATE_FAILED'}
    if created_cancel:
        return {'ok': True, 'state': 'CANCELLED'}

    data, err = _read_json_file(record_path)
    if err is not None:
        return {'ok': False, 'code': err}
    decision = data.get('decision')
    if decision == 'cancel' and set(data) == {'decision'}:
        return {'ok': True, 'state': 'CANCELLED'}
    if decision == 'launch' and set(data) == {'decision', 'boot_id'} and _valid_boot_id(data.get('boot_id')):
        return {'ok': True, 'state': 'LAUNCHED', 'boot_id': data['boot_id']}
    return {'ok': False, 'code': 'LAUNCH_RECORD_INVALID'}

try:
    reply = main()
except Exception:
    reply = {'ok': False, 'code': 'CANCEL_CLAIM_FAILED'}
sys.stdout.write(json.dumps(reply, separators=(',', ':'), sort_keys=True))
sys.stdout.flush()
'''

_REQUIRED_HOST_KEYS = frozenset(('host', 'user', 'repo_path', 'executable', 'config_dirs'))
_ALLOWED_HOST_KEYS = _REQUIRED_HOST_KEYS | frozenset(
    ('port', 'base', 'ssh_config', 'signin_dir', 'writable_state_dir', 'places'))
_DEFAULT_HOST_PLACES = 1
_DEFAULT_TIMEOUT_SECONDS = 600
_DEFAULT_MAX_FILE_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 1024
# The advisory test supervisor binds these names at import time.
_DEFAULT_MAX_TOTAL_BYTES = DEFAULT_MAX_TOTAL_BYTES
_DEFAULT_MAX_ENTRIES = DEFAULT_MAX_ENTRIES
DEFAULT_MAX_PROMPT_BYTES = remote_run_process.MAX_PROMPT_BYTES
_DEFAULT_MAX_STDOUT_BYTES = MAX_STDOUT_BYTES
_DEFAULT_MAX_STDERR_BYTES = MAX_STDERR_BYTES

_ACTIVE_PLACES_LOCK = threading.Lock()
_ACTIVE_PLACES: set[tuple[str, int]] = set()
_GATE_STATE_LOCK = threading.Lock()
_GATE_SHARED_HOLDERS: dict[str, int] = {}
_GATE_EXCLUSIVE_HOLDERS: set[str] = set()


def _place_key(host_key: str, place: int | None) -> tuple[str, int]:
    return (host_key, 0 if place is None else place)


def _lock_path(host_key: str, place: int | None = None) -> Path:
    digest = hashlib.sha256(host_key.encode('utf-8')).hexdigest()
    suffix = '' if place is None else f'.{place}'
    return _lock_dir() / f'{digest}.lock{suffix}'


def _acquire_host_lock(host_key: str, place: int | None = None) -> int | None:
    key = _place_key(host_key, place)
    with _ACTIVE_PLACES_LOCK:
        if key in _ACTIVE_PLACES:
            return None
        _ACTIVE_PLACES.add(key)

    fd: int | None = None
    try:
        lock_dir = _lock_dir()
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path = _lock_path(host_key, place)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            fd = None
            with _ACTIVE_PLACES_LOCK:
                _ACTIVE_PLACES.discard(key)
            return None
        return fd
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        with _ACTIVE_PLACES_LOCK:
            _ACTIVE_PLACES.discard(key)
        raise


def _release_host_lock(host_key: str, fd: int, place: int | None = None) -> None:
    key = _place_key(host_key, place)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    finally:
        with _ACTIVE_PLACES_LOCK:
            _ACTIVE_PLACES.discard(key)


def _acquire_host_gate(host_key: str, *, shared: bool) -> int | None:
    """Take the host gate: shared for a place run, exclusive for a whole host.

    Every entry for the host takes this same gate, so an entry that states no
    number and one that states a number always see each other. Cross-process
    exclusion is the ``flock`` on ``<digest>.lock``; the counters keep the
    same exclusion between threads of one controller.
    """
    with _GATE_STATE_LOCK:
        if shared:
            if host_key in _GATE_EXCLUSIVE_HOLDERS:
                return None
            _GATE_SHARED_HOLDERS[host_key] = _GATE_SHARED_HOLDERS.get(host_key, 0) + 1
        else:
            if host_key in _GATE_EXCLUSIVE_HOLDERS or _GATE_SHARED_HOLDERS.get(host_key):
                return None
            _GATE_EXCLUSIVE_HOLDERS.add(host_key)

    fd: int | None = None
    try:
        lock_dir = _lock_dir()
        lock_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(_lock_path(host_key), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(
                fd,
                (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB,
            )
        except BlockingIOError:
            os.close(fd)
            fd = None
            _release_gate_bookkeeping(host_key, shared)
            return None
        return fd
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        _release_gate_bookkeeping(host_key, shared)
        raise


def _release_gate_bookkeeping(host_key: str, shared: bool) -> None:
    with _GATE_STATE_LOCK:
        if shared:
            count = _GATE_SHARED_HOLDERS.get(host_key, 0) - 1
            if count > 0:
                _GATE_SHARED_HOLDERS[host_key] = count
            else:
                _GATE_SHARED_HOLDERS.pop(host_key, None)
        else:
            _GATE_EXCLUSIVE_HOLDERS.discard(host_key)


def _release_host_gate(host_key: str, fd: int, *, shared: bool) -> None:
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    finally:
        _release_gate_bookkeeping(host_key, shared)


def _host_place_indices(host_key: str) -> set[int]:
    """Return every numbered lock or hold recorded for ``host_key``.

    The files outlive a run, so the set names every place this host has ever
    used. An entry that states fewer places still has to see the others.
    """
    digest = hashlib.sha256(host_key.encode('utf-8')).hexdigest()
    prefixes = (f'{digest}.lock.', f'{digest}.hold.')
    try:
        names = os.listdir(_lock_dir())
    except OSError:
        return set()
    indices: set[int] = set()
    for name in names:
        for prefix in prefixes:
            if name.startswith(prefix):
                suffix = name[len(prefix):]
                if (suffix and len(suffix) <= 9 and
                        all('0' <= ch <= '9' for ch in suffix) and
                        str(int(suffix)) == suffix):
                    indices.add(int(suffix))
                break
    return indices


def _host_hold_path(host_key: str, place: int | None = None) -> Path:
    digest = hashlib.sha256(host_key.encode('utf-8')).hexdigest()
    suffix = '' if place is None else f'.{place}'
    return _lock_dir() / f'{digest}.hold{suffix}'


def _read_host_hold(host_key: str, place: int | None = None) -> dict[str, Any] | None:
    hold_path = _host_hold_path(host_key, place)
    try:
        raw = hold_path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _persist_host_hold(
    host_key: str,
    metadata: Mapping[str, Any],
    place: int | None = None,
) -> None:
    lock_dir = _lock_dir()
    lock_dir.mkdir(parents=True, exist_ok=True)
    hold_path = _host_hold_path(host_key, place)
    digest = hashlib.sha256(host_key.encode('utf-8')).hexdigest()
    suffix = '' if place is None else f'.{place}'
    fd, tmp_name = tempfile.mkstemp(dir=lock_dir, prefix=f'.{digest}{suffix}.hold.')
    tmp_path = Path(tmp_name)
    try:
        try:
            handle = os.fdopen(fd, 'w', encoding='utf-8')
        except BaseException:
            os.close(fd)
            raise
        with handle:
            json.dump(dict(metadata), handle, separators=(',', ':'), sort_keys=True)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, hold_path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _clear_host_hold(host_key: str, place: int | None = None) -> None:
    _host_hold_path(host_key, place).unlink(missing_ok=True)


class _InvalidInput(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or 0x7f <= ord(ch) <= 0x9f for ch in value)


def _validate_host_entry(host_entry: Any) -> dict[str, Any]:
    if not isinstance(host_entry, Mapping):
        raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
    keys = set(host_entry.keys())
    if not _REQUIRED_HOST_KEYS.issubset(keys) or not keys.issubset(_ALLOWED_HOST_KEYS):
        raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
    ssh_config = host_entry.get('ssh_config', False)
    if type(ssh_config) is not bool:
        raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
    places = host_entry.get('places', _DEFAULT_HOST_PLACES)
    if type(places) is not int or places < 1:
        raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
    try:
        valid_host = remote_run_process._validate_host(host_entry['host'])
        valid_user = remote_run_process._validate_user(host_entry['user'])
        if remote_run_dir._target(valid_user, valid_host) is None:
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
        valid_repo_path = remote_run_process._validate_remote_path(
            host_entry['repo_path'], allow_slash_only=False
        )
        if not remote_run_dir._absolute(valid_repo_path):
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
        valid_executable = remote_run_process._validate_remote_path(
            host_entry['executable'], allow_slash_only=False
        )
        if 'port' in host_entry and host_entry['port'] is not None:
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
        valid_port = None
        valid_base = None
        if 'base' in host_entry:
            base_val = host_entry['base']
            remote_run_process._validate_remote_path(base_val, allow_slash_only=False)
            if not remote_run_dir._absolute(base_val):
                raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
            valid_base = base_val
    except RouteError:
        raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID) from None

    config_dirs = host_entry['config_dirs']
    if not isinstance(config_dirs, Mapping) or not config_dirs:
        raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
    validated_dirs: dict[str, str] = {}
    for acct, cfg_dir in config_dirs.items():
        if type(acct) is not str or not acct or _has_control_chars(acct):
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)
        try:
            validated_dir = remote_run_process._validate_remote_path(
                cfg_dir, allow_slash_only=False
            )
        except RouteError:
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID) from None
        validated_dirs[acct] = validated_dir

    signin_dir = host_entry.get('signin_dir')
    valid_signin_dir = None
    if signin_dir is not None:
        try:
            valid_signin_dir = remote_run_process._validate_remote_path(
                signin_dir, allow_slash_only=False
            )
        except RouteError:
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID) from None
        if not remote_run_dir._absolute(valid_signin_dir):
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)

    writable_state_dir = host_entry.get('writable_state_dir')
    valid_writable_state_dir = None
    if writable_state_dir is not None:
        try:
            valid_writable_state_dir = remote_run_process._validate_remote_path(
                writable_state_dir, allow_slash_only=False
            )
        except RouteError:
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID) from None
        if not remote_run_dir._absolute(valid_writable_state_dir):
            raise _InvalidInput(REMOTE_HOST_ENTRY_INVALID)

    return {
        'host': valid_host,
        'user': valid_user,
        'repo_path': valid_repo_path,
        'executable': valid_executable,
        'config_dirs': validated_dirs,
        'signin_dir': valid_signin_dir,
        'writable_state_dir': valid_writable_state_dir,
        'port': valid_port,
        'base': valid_base,
        'ssh_config': ssh_config,
        'places': places,
    }


def _build_mapper(remote_dir: str) -> Callable[[Any], str | None]:
    prefix = remote_dir + '/'

    def mapper(host_path: Any) -> str | None:
        if type(host_path) is not str or not host_path.startswith(prefix):
            return None
        if '\x00' in host_path or '\\' in host_path or _has_control_chars(host_path):
            return None
        rel = host_path[len(prefix):]
        if not rel:
            return None
        try:
            encoded = rel.encode('utf-8', 'strict')
        except UnicodeError:
            return None
        if len(encoded) > remote_run_dir._PATH_LIMIT:
            return None
        parts = rel.split('/')
        if any(part in ('', '.', '..') or part.casefold() == '.git' for part in parts):
            return None
        return rel

    return mapper


def _to_screen_entries(entries: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    screen_entries: list[dict[str, Any]] = []
    for entry in entries:
        status = entry['status']
        kind = entry['kind']
        if status == 'removed':
            screen_entries.append({
                'path': entry['path'],
                'kind': remote_run_result.KIND_REMOVAL,
            })
        elif kind == 'file':
            screen_entries.append({
                'path': entry['path'],
                'kind': remote_run_result.KIND_FILE,
                'size': entry['size'],
            })
        else:
            screen_entries.append({
                'path': entry['path'],
                'kind': kind,
            })
    return screen_entries


def _valid_history_files(history_files: Any) -> bool:
    return (type(history_files) is dict and set(history_files) == set(HISTORY_FILES) and
            all(type(history_files[name]) is bytes for name in HISTORY_FILES) and
            sum(len(history_files[name]) for name in HISTORY_FILES) <= HISTORY_MAX_BYTES)


def _split_history(
    entries: Sequence[Mapping[str, Any]],
    history_files: Mapping[str, bytes],
) -> tuple[list[Mapping[str, Any]], bool]:
    """Take the history extract out of a collected set (#4200).

    Returns the other entries and whether the extract came back exactly as
    written: each file added, regular, not executable and with the same
    bytes, and nothing else under ``HISTORY_DIR``.
    """
    prefix = HISTORY_DIR + '/'
    expected = {prefix + name: history_files[name] for name in HISTORY_FILES}
    seen: dict[str, Mapping[str, Any]] = {}
    other: list[Mapping[str, Any]] = []
    unchanged = True
    for entry in entries:
        path = entry.get('path') if isinstance(entry, Mapping) else None
        if path == HISTORY_DIR or (type(path) is str and path.startswith(prefix)):
            if path in expected and path not in seen:
                seen[path] = entry
            else:
                unchanged = False
            continue
        other.append(entry)
    if set(seen) != set(expected):
        return other, False
    for path, entry in seen.items():
        if (entry.get('status') != 'added' or entry.get('kind') != 'file' or
                entry.get('executable') is not False or
                entry.get('content') != expected[path]):
            unchanged = False
    return other, unchanged


def _lock_dir() -> Path:
    return Path(tempfile.gettempdir()) / 'llmtool-remote-host-locks'


def _launch_record_path_for(effective_base: str, remote_dir: str) -> str:
    match = _RUN_DIR_NAME_RE.search(remote_dir)
    if match is not None:
        run_id = match.group(1)
    else:
        run_id = hashlib.sha256(remote_dir.encode('utf-8')).hexdigest()[:32]
    return f'{effective_base}/llmtool-run-launch.{run_id}'


def _build_host_check_ssh_argv(
    *,
    host: str,
    user: str,
    port: int | None,
    launch_record_path: str,
    use_user_ssh_config: bool = False,
) -> tuple[str, ...]:
    ssh_argv: list[str] = ['ssh']
    if not use_user_ssh_config:
        ssh_argv.extend(['-F', '/dev/null'])
    ssh_argv.extend([
        '-T',
        '-o', 'BatchMode=yes',
        '-o', 'ForwardAgent=no',
        '-o', 'ForwardX11=no',
        '-o', 'ClearAllForwardings=yes',
        '-o', 'PermitLocalCommand=no',
        *_SSH_LIVENESS_OPTIONS,
    ])
    if port is not None:
        ssh_argv.extend(['-p', str(port)])
    ssh_argv.extend([f'{user}@{host}', 'python3', '-I', '-X', 'utf8', '-', launch_record_path])
    return tuple(ssh_argv)


def _run_host_check_script(
    *,
    host: str,
    user: str,
    port: int | None,
    launch_record_path: str,
    script: str,
    timeout: int | float,
    process_transport: Callable[..., Any] | None,
    use_user_ssh_config: bool = False,
) -> dict[str, Any] | None:
    ssh_argv = _build_host_check_ssh_argv(
        host=host,
        user=user,
        port=port,
        launch_record_path=launch_record_path,
        use_user_ssh_config=use_user_ssh_config,
    )
    execute_transport = process_transport if process_transport is not None else remote_run_process._ssh_transport
    # A host that is reached through the user's SSH configuration may be
    # powered on by this first connection, so it gets the run's own wait
    # (#3987). Other entries keep the short check limit.
    call_timeout = timeout if use_user_ssh_config else min(timeout, _HOST_CHECK_TIMEOUT_SECONDS)
    try:
        result = execute_transport(
            ssh_argv,
            script,
            call_timeout,
        )
    except Exception:
        return None
    stdout = getattr(result, 'stdout', None)
    returncode = getattr(result, 'returncode', None)
    if (type(returncode) is not int or returncode != 0 or
            type(stdout) is not bytes or len(stdout) > _HOST_CHECK_ANSWER_LIMIT):
        return None
    try:
        data = json.loads(stdout.decode('utf-8'))
    except (UnicodeError, ValueError):
        return None
    if type(data) is not dict or data.get('ok') is not True:
        return None
    return data


def _check_host_hold_clearance(
    *,
    host: str,
    user: str,
    port: int | None,
    launch_record_path: str,
    timeout: int | float,
    process_transport: Callable[..., Any] | None,
    use_user_ssh_config: bool = False,
) -> bool:
    data = _run_host_check_script(
        host=host,
        user=user,
        port=port,
        launch_record_path=launch_record_path,
        script=_HOST_HOLD_CHECK_SCRIPT,
        timeout=timeout,
        process_transport=process_transport,
        use_user_ssh_config=use_user_ssh_config,
    )
    if data is None or set(data) != {'ok', 'state'}:
        return False
    return data.get('state') in ('CANCELLED', 'TERMINATED', 'REBOOTED')


def _wait_for_host_hold_clearance(
    *,
    host: str,
    user: str,
    port: int | None,
    launch_record_path: str,
    timeout: int | float,
    process_transport: Callable[..., Any] | None,
    use_user_ssh_config: bool = False,
    wait_seconds: float = _CLEANUP_CONFIRMATION_WAIT_SECONDS,
    poll_seconds: float = _CLEANUP_CONFIRMATION_POLL_SECONDS,
) -> bool:
    """Wait briefly for a started run's termination record or host restart.

    Returns True only when the host proves the run ended (TERMINATED) or the
    host restarted (REBOOTED). Returns False immediately if the host cannot be
    reached or answers unexpectedly, or once ``wait_seconds`` elapses without
    proof (including SAME_BOOT, RECORD_ABSENT, or any other non-proof state).
    """
    deadline = time.monotonic() + wait_seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        data = _run_host_check_script(
            host=host,
            user=user,
            port=port,
            launch_record_path=launch_record_path,
            script=_HOST_HOLD_CHECK_SCRIPT,
            timeout=min(timeout, remaining),
            process_transport=process_transport,
            use_user_ssh_config=use_user_ssh_config,
        )
        if data is None or set(data) != {'ok', 'state'}:
            return False
        state = data.get('state')
        if state in ('TERMINATED', 'REBOOTED'):
            return time.monotonic() <= deadline
        if state != 'SAME_BOOT':
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(poll_seconds, remaining))


def _attempt_cancel_claim(
    *,
    host: str,
    user: str,
    port: int | None,
    launch_record_path: str,
    timeout: int | float,
    process_transport: Callable[..., Any] | None,
    use_user_ssh_config: bool = False,
) -> tuple[str, str | None]:
    data = _run_host_check_script(
        host=host,
        user=user,
        port=port,
        launch_record_path=launch_record_path,
        script=_HOST_CANCEL_CLAIM_SCRIPT,
        timeout=timeout,
        process_transport=process_transport,
        use_user_ssh_config=use_user_ssh_config,
    )
    if data is None:
        return ('UNKNOWN', None)
    if set(data) == {'ok', 'state'} and data.get('state') == 'CANCELLED':
        return ('CANCELLED', None)
    if (set(data) == {'ok', 'state', 'boot_id'} and
            data.get('state') == 'LAUNCHED' and
            remote_run_process._is_valid_boot_id(data.get('boot_id'))):
        return ('LAUNCHED', data['boot_id'])
    return ('UNKNOWN', None)


def _clear_hold_if_proven(
    *,
    host_key: str,
    place: int | None,
    hold_info: Mapping[str, Any],
    host: str,
    user: str,
    port: int | None,
    timeout: int | float,
    process_transport: Callable[..., Any] | None,
    use_user_ssh_config: bool,
) -> bool:
    launch_record_path_from_hold = hold_info.get('launch_record_path')
    valid_hold_record_path: str | None = None
    if type(launch_record_path_from_hold) is str:
        try:
            valid_hold_record_path = remote_run_process._validate_remote_path(
                launch_record_path_from_hold, allow_slash_only=False
            )
        except RouteError:
            valid_hold_record_path = None
    if valid_hold_record_path is None:
        return False
    if not _check_host_hold_clearance(
        host=host,
        user=user,
        port=port,
        launch_record_path=valid_hold_record_path,
        timeout=timeout,
        process_transport=process_transport,
        use_user_ssh_config=use_user_ssh_config,
    ):
        return False
    try:
        _clear_host_hold(host_key, place)
    except OSError:
        return False
    return True


def _admit_host_place(
    *,
    host_key: str,
    places: int,
    host: str,
    user: str,
    port: int | None,
    timeout: int | float,
    process_transport: Callable[..., Any] | None,
    use_user_ssh_config: bool,
) -> tuple[tuple[int, ...], int | None, str | None]:
    """Take one free place, freeing a held place the way the host is freed.

    Returns ``((gate_fd,), None, None)`` for a whole-host run,
    ``((gate_fd, place_fd), place, None)`` for a stated-place run, or
    ``((), None, REMOTE_HOST_BUSY|REMOTE_HOST_HELD)`` when none is free.

    Every entry takes the host gate, so an entry that states no number and an
    entry that states a number see each other. A numbered lock or hold outside
    this entry's stated places still reduces the places available, so lowering
    the number never ignores one already recorded.
    """

    def free_hold(place: int | None, hold_info: Mapping[str, Any]) -> bool:
        return _clear_hold_if_proven(
            host_key=host_key,
            place=place,
            hold_info=hold_info,
            host=host,
            user=user,
            port=port,
            timeout=timeout,
            process_transport=process_transport,
            use_user_ssh_config=use_user_ssh_config,
        )

    existing = _host_place_indices(host_key)

    if places <= 1:
        gate_fd = _acquire_host_gate(host_key, shared=False)
        if gate_fd is None:
            return ((), None, REMOTE_HOST_BUSY)
        refusal: str | None = None
        try:
            # The hold with no place in its name holds the whole host.
            legacy_hold = _read_host_hold(host_key)
            if legacy_hold is not None and not free_hold(None, legacy_hold):
                refusal = REMOTE_HOST_HELD
            else:
                for place in sorted(existing):
                    lock_fd = _acquire_host_lock(host_key, place)
                    if lock_fd is None:
                        refusal = REMOTE_HOST_BUSY
                        break
                    try:
                        hold_info = _read_host_hold(host_key, place)
                        if hold_info is not None and not free_hold(place, hold_info):
                            refusal = REMOTE_HOST_HELD
                            break
                    finally:
                        _release_host_lock(host_key, lock_fd, place)
            if refusal is None:
                return ((gate_fd,), None, None)
        except BaseException:
            _release_host_gate(host_key, gate_fd, shared=False)
            raise
        _release_host_gate(host_key, gate_fd, shared=False)
        return ((), None, refusal)

    gate_fd = _acquire_host_gate(host_key, shared=True)
    if gate_fd is None:
        return ((), None, REMOTE_HOST_BUSY)

    acquired_place: int | None = None
    acquired_place_fd: int | None = None
    refusal = None
    try:
        # The pre-#3987 hold (no place in its name) still holds the whole host.
        legacy_hold = _read_host_hold(host_key)
        if legacy_hold is not None and not free_hold(None, legacy_hold):
            refusal = REMOTE_HOST_HELD
        else:
            # Locks and holds outside this entry's stated places still occupy
            # places, so a lower number cannot ignore them.
            extra_occupied = 0
            extra_held = 0
            for place in sorted(existing):
                if place < places:
                    continue
                lock_fd = _acquire_host_lock(host_key, place)
                if lock_fd is None:
                    extra_occupied += 1
                    continue
                try:
                    hold_info = _read_host_hold(host_key, place)
                    if hold_info is not None and not free_hold(place, hold_info):
                        extra_occupied += 1
                        extra_held += 1
                finally:
                    _release_host_lock(host_key, lock_fd, place)

            if extra_occupied >= places:
                refusal = REMOTE_HOST_HELD if extra_held else REMOTE_HOST_BUSY
            else:
                occupied_in_range = 0
                held_in_range = 0
                for place in range(places):
                    if extra_occupied + occupied_in_range >= places:
                        break
                    lock_fd = _acquire_host_lock(host_key, place)
                    if lock_fd is None:
                        occupied_in_range += 1
                        continue
                    hold_info = _read_host_hold(host_key, place)
                    if hold_info is None:
                        acquired_place = place
                        acquired_place_fd = lock_fd
                        break
                    if free_hold(place, hold_info):
                        acquired_place = place
                        acquired_place_fd = lock_fd
                        break
                    _release_host_lock(host_key, lock_fd, place)
                    occupied_in_range += 1
                    held_in_range += 1

                if acquired_place_fd is None:
                    if extra_held or held_in_range:
                        refusal = REMOTE_HOST_HELD
                    else:
                        refusal = REMOTE_HOST_BUSY
    except BaseException:
        if acquired_place_fd is not None:
            _release_host_lock(host_key, acquired_place_fd, acquired_place)
        _release_host_gate(host_key, gate_fd, shared=True)
        raise

    if acquired_place_fd is not None:
        return ((gate_fd, acquired_place_fd), acquired_place, None)
    _release_host_gate(host_key, gate_fd, shared=True)
    return ((), None, refusal or REMOTE_HOST_BUSY)


def _combined_launch_state(call_states: Sequence[str]) -> str:
    """Name the launch state of the whole run from its runner calls.

    Calls that never reached the process transport are not in ``call_states``.
    One launched call makes the run launched; otherwise any uncertain call makes
    it uncertain; only a run whose every transport call was proved not launched
    (or that made none) is not launched.
    """
    if LAUNCH_STATE_LAUNCHED in call_states:
        return LAUNCH_STATE_LAUNCHED
    if any(state != LAUNCH_STATE_NOT_LAUNCHED for state in call_states):
        return LAUNCH_STATE_UNCERTAIN
    return LAUNCH_STATE_NOT_LAUNCHED


def _write_new_inode(path: Path, data: bytes, mode: int) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix='.llmtool-apply-')
    tmp_path = Path(tmp_name)
    try:
        try:
            handle = os.fdopen(fd, 'wb')
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(data)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _apply_entries_to_d6(d6_root: Path, entries: Sequence[Mapping[str, Any]]) -> None:
    resolved_root = d6_root.resolve(strict=True)
    for entry in entries:
        rel = entry['path']
        parts = rel.split('/')
        check_parts = parts[:-1] if entry['status'] == 'removed' else parts
        current = d6_root
        for part in check_parts:
            current = current / part
            if current.is_symlink():
                raise ValueError('symlink in d6 target path')
        target = d6_root / rel
        resolved_parent = target.parent.resolve(strict=False)
        if resolved_parent != resolved_root and resolved_root not in resolved_parent.parents:
            raise ValueError('target parent outside d6 root')

    undo: list[tuple[Any, ...]] = []
    try:
        for entry in entries:
            target = d6_root / entry['path']
            if entry['status'] == 'removed':
                if target.is_symlink():
                    undo.append(('symlink', target, os.readlink(target)))
                    target.unlink()
                elif target.is_file():
                    mode = stat.S_IMODE(target.stat().st_mode)
                    data = target.read_bytes()
                    undo.append(('file', target, data, mode))
                    target.unlink()
                elif target.is_dir():
                    mode = stat.S_IMODE(target.stat().st_mode)
                    os.rmdir(target)
                    undo.append(('dir', target, mode))
            else:
                missing_dirs: list[Path] = []
                parent = target.parent
                while parent != d6_root and not parent.exists():
                    missing_dirs.append(parent)
                    parent = parent.parent
                for missing_dir in reversed(missing_dirs):
                    missing_dir.mkdir()
                    undo.append(('mkdir', missing_dir))

                if target.is_symlink():
                    raise ValueError('symlink in d6 target path')
                if target.exists():
                    if target.is_dir():
                        raise IsADirectoryError(target)
                    mode = stat.S_IMODE(target.stat().st_mode)
                    data = target.read_bytes()
                    undo_item: tuple[Any, ...] = ('file', target, data, mode)
                else:
                    undo_item = ('absent', target)

                _write_new_inode(
                    target,
                    entry['content'],
                    0o755 if entry['executable'] else 0o644,
                )
                undo.append(undo_item)
    except Exception:
        for action in reversed(undo):
            kind = action[0]
            try:
                if kind == 'file':
                    _, path, data, mode = action
                    _write_new_inode(path, data, mode)
                elif kind == 'symlink':
                    _, path, link_target = action
                    os.symlink(link_target, path)
                elif kind == 'dir':
                    _, path, mode = action
                    path.mkdir()
                    os.chmod(path, mode)
                elif kind == 'absent':
                    _, path = action
                    if path.is_symlink() or path.is_file():
                        path.unlink()
                elif kind == 'mkdir':
                    _, path = action
                    path.rmdir()
            except OSError:
                pass
        raise


def run_remote_developer(
    *,
    host_entry: Mapping[str, Any],
    d6_root: str | Path,
    head_sha: str,
    ref: str,
    write_paths: Sequence[str],
    account_name: str,
    run_fn: Callable[[Any, Callable[[Any], str | None]], Any],
    cli: str = 'claude',
    opencode_settings: Mapping[str, Any] | None = None,
    prompt: str | bytes | None = None,
    expected_executable: str | None = None,
    base: str | None = None,
    port: int | None = None,
    timeout: int = _DEFAULT_TIMEOUT_SECONDS,
    max_file_bytes: int = _DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    dir_transport: Callable[..., Any] | None = None,
    process_transport: Callable[..., Any] | None = None,
    max_prompt_bytes: int = DEFAULT_MAX_PROMPT_BYTES,
    max_stdout_bytes: int = _DEFAULT_MAX_STDOUT_BYTES,
    max_stderr_bytes: int = _DEFAULT_MAX_STDERR_BYTES,
    history_files: Mapping[str, bytes] | None = None,
    request_tests: Callable[..., Any] | None = None,
    required_points: Any = None,
    practice: bool = False,
) -> dict[str, Any]:
    """Run one complete remote Developer execution for ``account_name`` on ``host_entry``.

    With request_tests, /tmp/llmtool-tests/request-tests asks the supervisor
    to call request_tests(directory=..., timeout=...) with the prepared path
    and remaining seconds. It returns (response, record pair) or (code, None).
    The callback must respect that budget and supply already screened text.
    test_requests counts requests received, including one interrupted by a
    stop. Its results list holds (exit status, output digest) per answer.

    Every returned result names ``launch_state``: ``LAUNCHED``, ``NOT_LAUNCHED``
    or ``UNCERTAIN`` (#3897). ``NOT_LAUNCHED`` is named only when no command
    reached the host's process transport or the host script itself gave a
    complete, consistent report that it stopped before starting the sandboxed
    CLI. Contradictory evidence (contradictory frames, an unconfirmed process
    cleanup, or a launch record the host still holds or cannot read) makes the
    run ``UNCERTAIN``.

    The host entry may state ``places``: the whole number of runs (1 or more,
    default 1) that this host may carry at once. Without it the host carries
    one run, as before. A run whose process cleanup is unconfirmed holds only
    its own place when ``places`` is stated; a hold recorded without a place
    still holds the whole host.

    ``cli='opencode'`` asks for an OpenCode run: the caller gives the Task's
    settings (``opencode_settings``) and the ``prompt``, and the host entry
    must name ``signin_dir``, the account's sign-in directory on that
    host (the `opencode` child of its data home). The sandbox binds that
    directory at a fixed sandbox path instead of a Claude configuration
    directory, the Task's settings are a read-only directory outside the
    writable run directory, and the CLI receives the prompt on its input. The
    caller's ``run_fn`` starts the OpenCode CLI through the same runner.

    ``cli='agy'`` asks for an AGY run: the host entry must name
    ``writable_state_dir``, the one directory of the login home where AGY
    keeps its sign-in and state, and the caller gives the prompt (the same
    value it puts in the CLI's arguments). The sandbox binds that directory writable in place and sets
    ``AGY_HOME`` to it; the CLI's own arguments (including the prompt and its
    ``--log-file``) are passed through unchanged. The host returns the bounded
    log content; an AGY result carries it as ``log``, and the log file itself
    is never applied to the D6 as Developer work. The prompt is validated here
    and is never written to a hold record, refusal or result. Every other run
    is the unchanged Claude run.

    #4200: ``max_prompt_bytes`` bounds a prompt given here (OpenCode, AGY);
    ``max_stdout_bytes`` and ``max_stderr_bytes`` reach the host runner; each
    defaults to the value main uses. ``history_files`` (default None: nothing
    is written) is a history extract, ``HISTORY_FILES`` mapped to bytes, at
    most ``HISTORY_MAX_BYTES`` together. It is written into ``HISTORY_DIR`` of
    the run directory after prepare and before any launch; a write failure
    ends the run not launched. At collect it is taken out of the returned set
    only when it came back exactly as written; any change to it refuses the
    run with ``REMOTE_HISTORY_CHANGED`` and nothing is applied.

    #4139: a Claude or OpenCode result whose launch state is not
    ``NOT_LAUNCHED`` carries ``sandbox_evidence`` when the supervisor received
    the probe's evidence on the last call that reached the host: the four
    points and the digest exactly as remote_sandbox_evidence parses them. Any
    other result has no such key, except the one below. Nothing here decides
    anything from it.

    #4202: ``required_points`` (default None) is the set of the host probe's
    points that must be proved for this run (a non-empty set of names from
    ``remote_run_process.REQUIRED_POINT_NAMES``); anything else is refused
    with ``REMOTE_ARGUMENT_INVALID`` before any connection. The host compares
    its probe with it before anything is launched or recorded as launched;
    when a required point is not literally True the run ends
    ``REMOTE_BOUNDARY_UNPROVED`` and ``NOT_LAUNCHED``, and that result (for
    any CLI) still carries the probe's ``sandbox_evidence``. Without a
    requirement everything is as before.

    #4950: with ``practice`` (default False) the run directory is prepared
    with a practice repository of its own, the probe's ``git`` point demands
    it, and the collected files and the count of a stopped run leave exactly
    that repository out; a ``.git`` at any other place is refused as before.
    When it cannot be made the run ends with the code of ``prepare``: nothing
    is started and it is not tried again without the repository. Every result
    of a run whose directory was prepared so carries ``PRACTICE_KEY`` with
    True; no other result has that key. Anything but a boolean is refused
    with ``REMOTE_ARGUMENT_INVALID`` before any connection. A ``request_tests``
    callback reads the same run directory but is called as before, so the
    caller that asks for ``practice`` must build the callback with it too.
    """
    not_launched = LAUNCH_STATE_NOT_LAUNCHED
    agy_prompt_bytes: bytes | None = None
    try:
        entry = _validate_host_entry(host_entry)
    except _InvalidInput as exc:
        return {'ok': False, 'code': exc.code, 'removal': None, 'removal_confirmed': True,
                'launch_state': not_launched}

    if type(account_name) is not str or account_name not in entry['config_dirs']:
        return {'ok': False, 'code': REMOTE_ACCOUNT_MISSING, 'removal': None, 'removal_confirmed': True,
                'launch_state': not_launched}
    account_config_dir = entry['config_dirs'][account_name]
    remote_writable_state_dir = None
    if cli == 'opencode':
        signin_dir = entry.get('signin_dir')
        if (signin_dir is None or
                signin_dir.rsplit('/', 1)[-1] !=
                remote_run_process.OPENCODE_SIGNIN_DIR_NAME):
            # OpenCode's sign-in is the `opencode` child of its data home; a
            # parent directory would export unrelated data (#3987 F1/F2).
            return {'ok': False, 'code': REMOTE_HOST_ENTRY_INVALID, 'removal': None,
                    'removal_confirmed': True, 'launch_state': not_launched}
        remote_config_dir = None
        remote_signin_dir = signin_dir
    elif cli == 'agy':
        remote_writable_state_dir = entry.get('writable_state_dir')
        if remote_writable_state_dir is None:
            # An AGY run needs the one directory it keeps its state in.
            return {'ok': False, 'code': REMOTE_HOST_ENTRY_INVALID, 'removal': None,
                    'removal_confirmed': True, 'launch_state': not_launched}
        remote_config_dir = None
        remote_signin_dir = None
    else:
        remote_config_dir = account_config_dir
        remote_signin_dir = None

    effective_base = base if base is not None else (entry['base'] or remote_run_dir._DEFAULT_BASE)
    effective_port = port if port is not None else entry['port']
    effective_expected_exe = expected_executable if expected_executable is not None else entry['executable']

    try:
        if not isinstance(d6_root, (str, Path)) or (type(d6_root) is str and not d6_root):
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        d6_path = Path(d6_root)
        if not d6_path.is_dir():
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        if (type(head_sha) is not str or remote_run_dir._SHA.fullmatch(head_sha) is None or
                type(ref) is not str or remote_run_dir._REF.fullmatch(ref) is None or
                not callable(run_fn) or (request_tests is not None and not callable(request_tests))):
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        if port is not None:
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        if type(practice) is not bool:
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        if cli not in ('claude', 'opencode', 'agy'):
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        if (not remote_run_dir._count(max_prompt_bytes, 1) or
                max_prompt_bytes > DEFAULT_MAX_PROMPT_BYTES or
                not remote_run_dir._count(max_stdout_bytes, 1) or
                max_stdout_bytes > MAX_STDOUT_BYTES or
                not remote_run_dir._count(max_stderr_bytes, 1) or
                max_stderr_bytes > MAX_STDERR_BYTES):
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        if history_files is not None and not _valid_history_files(history_files):
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        try:
            valid_required_points = remote_run_process.validate_required_points(
                required_points)
        except RouteError:
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID) from None
        if cli == 'opencode':
            try:
                remote_run_process._encode_opencode_settings(opencode_settings)
                if len(remote_run_process._validate_prompt(prompt)) > max_prompt_bytes:
                    raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
            except RouteError:
                raise _InvalidInput(REMOTE_ARGUMENT_INVALID) from None
        elif cli == 'agy':
            # AGY takes its prompt as a CLI argument. The request names the
            # same value so an incomplete run is refused before any
            # connection; it is not stored anywhere.
            if opencode_settings is not None:
                raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
            try:
                agy_prompt_bytes = remote_run_process._validate_prompt(prompt)
            except RouteError:
                raise _InvalidInput(REMOTE_ARGUMENT_INVALID) from None
            if len(agy_prompt_bytes) > max_prompt_bytes:
                raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        elif opencode_settings is not None or prompt is not None:
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        if (not remote_run_dir._absolute(effective_base) or
                not remote_run_dir._count(timeout, 1) or
                not remote_run_dir._count(max_file_bytes, 1) or
                not remote_run_dir._count(max_total_bytes, 1) or
                not remote_run_dir._count(max_entries, 1)):
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        try:
            remote_run_process._validate_expected_executable(effective_expected_exe)
            remote_run_process._validate_port(effective_port)
        except RouteError:
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID) from None
        if type(write_paths) not in (list, tuple):
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        for wp in write_paths:
            if type(wp) is not str or any(part.casefold() == '.git' for part in wp.split('/')):
                raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
        if remote_run_result.check_returned_set([], write_paths, max_file_bytes, max_total_bytes, max_entries)[0] != remote_run_result.REMOTE_RESULT_ACCEPTED:
            raise _InvalidInput(REMOTE_ARGUMENT_INVALID)
    except _InvalidInput as exc:
        return {'ok': False, 'code': exc.code, 'removal': None, 'removal_confirmed': True,
                'launch_state': not_launched}

    host_key = entry['host'].casefold()
    lock_fds, place, refusal_code = _admit_host_place(
        host_key=host_key,
        places=entry['places'],
        host=entry['host'],
        user=entry['user'],
        port=effective_port,
        timeout=timeout,
        process_transport=process_transport,
        use_user_ssh_config=entry.get('ssh_config', False),
    )
    if refusal_code == REMOTE_HOST_BUSY:
        return {'ok': False, 'code': REMOTE_HOST_BUSY, 'removal': None, 'removal_confirmed': True,
                'launch_state': not_launched}
    if refusal_code == REMOTE_HOST_HELD:
        return {
            'ok': False,
            'code': REMOTE_HOST_HELD,
            'message': 'Host is held until confirmed cleanup or host restart.',
            'removal': None,
            'removal_confirmed': True,
            'process_cleanup_confirmed': False,
            'launch_state': not_launched,
        }

    # #4950: the one value for every step of this run; without the option no
    # step is given a word of it.
    practice_option = {'practice': True} if practice else {}
    practice_extra: dict[str, Any] = {}
    remote_dir: str | None = None
    call_launch_states: list[str] = []
    stop_extra = {}
    pm_run = developer_run_stop.current() if cli in ('claude', 'opencode') else None
    requests = remote_run_test_request.Requests(request_tests) if request_tests is not None else None
    launch_record_path: str | None = None
    removed_by_step = False
    removal_state: Any = None
    removal_confirmed = False
    failure_code: str | None = None
    caller_result: Any = None
    accepted_paths: tuple[str, ...] = ()
    hold_persisted = False
    cleanup_uncertain = False
    last_runner_error_code: str | None = None
    last_log_bytes: bytes | None = None
    last_log_relative: str | None = None
    # #4139: the evidence the supervisor received for the last call that
    # reached the host (None when that call brought none).
    last_sandbox_evidence: dict[str, Any] | None = None

    try:
        prep = remote_run_dir.prepare(
            user=entry['user'],
            host=entry['host'],
            repo_path=entry['repo_path'],
            sha=head_sha,
            ref=ref,
            timeout=timeout,
            base=effective_base,
            transport=dir_transport,
            **practice_option,
        )
        if practice and prep.get('ok'):
            practice_extra[PRACTICE_KEY] = True
        if not prep.get('ok'):
            removed_by_step = True
            removal_state = prep.get('removal')
            removal_confirmed = removal_state in (None, 'REMOVED', 'ALREADY_GONE')
            failure_code = prep.get('code', remote_run_dir.HOST_FAILED)
        elif history_files is not None and not (
                written := remote_run_dir.write_history(
                    user=entry['user'],
                    host=entry['host'],
                    directory=prep['directory'],
                    files=dict(history_files),
                    timeout=timeout,
                    base=effective_base,
                    transport=dir_transport,
                )).get('ok'):
            # Nothing was launched; the directory is removed below.
            remote_dir = prep['directory']
            failure_code = written.get('code', remote_run_dir.HOST_FAILED)
        else:
            remote_dir = prep['directory']
            launch_record_path = _launch_record_path_for(effective_base, remote_dir)
            base_process_transport = (
                process_transport if process_transport is not None else remote_run_process._ssh_transport
            )

            transport_calls = 0

            def tracked_process_transport(
                ssh_argv: Sequence[str],
                script: str,
                call_timeout: int | float,
            ) -> Any:
                nonlocal hold_persisted, transport_calls
                _persist_host_hold(
                    host_key,
                    {
                        'host': host_key,
                        'user': entry['user'],
                        'remote_dir': remote_dir,
                        'base': effective_base,
                        'launch_record_path': launch_record_path,
                    },
                    place=place,
                )
                hold_persisted = True
                transport_calls += 1
                if pm_run is None:
                    return base_process_transport(ssh_argv, script, call_timeout)
                with pm_run.active(remote=True):
                    return base_process_transport(ssh_argv, script, call_timeout)

            raw_runner = remote_run_process.build_remote_runner(
                host=entry['host'],
                user=entry['user'],
                remote_executable=entry['executable'],
                remote_dir=remote_dir,
                expected_executable=effective_expected_exe,
                config_dir=remote_config_dir,
                signin_dir=remote_signin_dir,
                opencode_settings=(opencode_settings if cli == 'opencode' else None),
                writable_state_dir=remote_writable_state_dir,
                prompt=(prompt if cli == 'opencode' else None),
                port=effective_port,
                max_stdout_bytes=max_stdout_bytes,
                max_stderr_bytes=max_stderr_bytes,
                launch_record_path=launch_record_path,
                transport=tracked_process_transport,
                requests=requests,
                use_user_ssh_config=entry.get('ssh_config', False),
                # #4202: passed only with a requirement, so a run without one
                # builds its runner exactly as before.
                **({'required_points': frozenset(valid_required_points)}
                   if valid_required_points is not None else {}),
                **practice_option,
            )

            def runner(
                argv: Sequence[str],
                cwd: Any,
                env: Mapping[str, str] | None,
                call_timeout: int | float,
            ) -> tuple[int, bytes, bytes]:
                nonlocal cleanup_uncertain, last_runner_error_code
                nonlocal last_log_bytes, last_log_relative, last_sandbox_evidence
                if pm_run is not None and pm_run.requested:
                    raise RouteError(developer_run_stop.REQUESTED)
                if cleanup_uncertain:
                    runner.last_cleanup_status = 'UNKNOWN'
                    raise RouteError(REMOTE_PROCESS_CLEANUP_UNCONFIRMED, facts={'result_known': False})
                calls_before = transport_calls
                runner.last_log = None
                runner.last_log_path = None
                runner.last_log_relative = None
                last_log_bytes = None
                last_log_relative = None
                try:
                    try:
                        result = raw_runner(argv, cwd, env, call_timeout)
                    finally:
                        if transport_calls > calls_before:
                            call_state = getattr(raw_runner, 'last_launch_state', None)
                            if call_state not in remote_run_process.LAUNCH_STATES:
                                call_state = LAUNCH_STATE_UNCERTAIN
                            elif (call_state == LAUNCH_STATE_NOT_LAUNCHED and
                                    getattr(raw_runner, 'last_cleanup_status', None) != 'CONFIRMED'):
                                # A process cleanup that is not confirmed
                                # contradicts "nothing was started".
                                call_state = LAUNCH_STATE_UNCERTAIN
                            call_launch_states.append(call_state)
                            runner.last_log = getattr(raw_runner, 'last_log', None)
                            runner.last_log_path = getattr(raw_runner, 'last_log_path', None)
                            runner.last_log_relative = getattr(raw_runner, 'last_log_relative', None)
                            last_log_bytes = runner.last_log
                            last_log_relative = runner.last_log_relative
                            # #4139: each call that reached the host replaces
                            # the evidence, so a retry keeps only its own.
                            last_sandbox_evidence = received_sandbox_evidence(
                                getattr(raw_runner, 'last_sandbox_evidence', None))
                except BaseException as exc:
                    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
                        last_runner_error_code = REMOTE_RUN_TIMEOUT
                    elif isinstance(exc, RouteError):
                        last_runner_error_code = exc.code
                    else:
                        last_runner_error_code = REMOTE_CALLER_FAILED
                    if transport_calls > calls_before and raw_runner.last_cleanup_status != 'CONFIRMED':
                        cleanup_uncertain = True
                    runner.last_cleanup_status = (
                        'UNKNOWN' if cleanup_uncertain
                        else ('CONFIRMED' if transport_calls == calls_before else raw_runner.last_cleanup_status)
                    )
                    raise
                if transport_calls > calls_before and raw_runner.last_cleanup_status != 'CONFIRMED':
                    cleanup_uncertain = True
                    runner.last_cleanup_status = 'UNKNOWN'
                else:
                    runner.last_cleanup_status = raw_runner.last_cleanup_status
                return result

            runner.last_cleanup_status = raw_runner.last_cleanup_status
            runner.last_log = None
            runner.last_log_path = None
            runner.last_log_relative = None
            mapper = _build_mapper(remote_dir)
            try:
                caller_result = run_fn(runner, mapper)
            except (TimeoutError, subprocess.TimeoutExpired):
                failure_code = REMOTE_RUN_TIMEOUT
            except RouteError as exc:
                failure_code = exc.code
            except Exception:
                failure_code = REMOTE_CALLER_FAILED

            if pm_run is not None and pm_run.requested:
                # Even a caught transport error or a racing successful frame
                # must not allow a collect, timeout snapshot or another call.
                failure_code = developer_run_stop.REQUESTED

            # Only a host timeout frame proves a stop. A late normal exit can
            # also raise TimeoutError but has no stop report.
            stop = getattr(raw_runner, 'last_stop', None)
            if (type(stop) is tuple and not cleanup_uncertain
                    and (cli, failure_code) in (('claude', 'CLAUDE_TIMEOUT'),
                                                ('opencode', REMOTE_RUN_TIMEOUT))
                    and _combined_launch_state(call_launch_states) == LAUNCH_STATE_LAUNCHED):
                activity, commands = stop
                try:
                    counts = remote_run_dir.changed_counts(
                        user=entry['user'], host=entry['host'], repo_path=entry['repo_path'],
                        directory=remote_dir, sha=head_sha, timeout=timeout,
                        base=effective_base, transport=dir_transport, **practice_option)
                except Exception:
                    # A diagnostic transport failure must never replace the
                    # route failure or prevent the normal removal below.
                    counts = None
                if counts is not None and history_files is not None:
                    # The extract is not the run's work (#4200).
                    counts = {
                        'changed_files': max(0, counts['changed_files'] - len(HISTORY_FILES)),
                        'changed_bytes': max(0, counts['changed_bytes'] - sum(
                            len(history_files[name]) for name in HISTORY_FILES)),
                    }
                    if counts['changed_files'] == 0:
                        counts['changed_bytes'] = 0
                if counts is not None:
                    stop_extra['stopped_run'] = {**activity, **counts}
                if commands is not None:
                    stop_extra['stop_commands'] = commands

            if failure_code is None and not cleanup_uncertain:
                # The extract comes back with the run's own entries, so the
                # host bounds make room for it; the run's entries are still
                # screened below with the caller's own bounds.
                history_sizes = ([len(history_files[name]) for name in HISTORY_FILES]
                                 if history_files is not None else [])
                collected = remote_run_dir.collect(
                    user=entry['user'],
                    host=entry['host'],
                    repo_path=entry['repo_path'],
                    directory=remote_dir,
                    sha=head_sha,
                    max_file_bytes=max([max_file_bytes, *history_sizes]),
                    max_total_bytes=max_total_bytes + sum(history_sizes),
                    max_entries=max_entries + len(history_sizes),
                    timeout=timeout,
                    base=effective_base,
                    transport=dir_transport,
                    **practice_option,
                )
                if not collected.get('ok'):
                    removed_by_step = True
                    removal_state = collected.get('removal')
                    removal_confirmed = removal_state in ('REMOVED', 'ALREADY_GONE')
                    failure_code = collected.get('code', remote_run_dir.HOST_FAILED)
                else:
                    entries = collected['entries']
                    history_unchanged = True
                    if history_files is not None:
                        entries, history_unchanged = _split_history(entries, history_files)
                    if cli == 'agy' and last_log_relative is not None:
                        # The AGY log is the run's own diagnostic record, not
                        # Developer work. The host normally removes it before
                        # collection; if a transport still reports it, take its
                        # bounded content for the caller and keep it out of the
                        # write-path screen and the D6.
                        kept_entries = []
                        for collected_entry in entries:
                            if (isinstance(collected_entry, Mapping) and
                                    collected_entry.get('path') == last_log_relative):
                                if (last_log_bytes is None and
                                        collected_entry.get('kind') == 'file'):
                                    encoded = collected_entry.get('content_b64')
                                    if type(encoded) is str:
                                        try:
                                            last_log_bytes = base64.b64decode(
                                                encoded, validate=True)
                                        except Exception:
                                            pass
                                continue
                            kept_entries.append(collected_entry)
                        entries = kept_entries
                    screen_code, accepted_paths = remote_run_result.check_returned_set(
                        _to_screen_entries(entries),
                        write_paths,
                        max_file_bytes,
                        max_total_bytes,
                        max_entries,
                    )
                    if not history_unchanged:
                        accepted_paths = ()
                        failure_code = REMOTE_HISTORY_CHANGED
                    elif screen_code != remote_run_result.REMOTE_RESULT_ACCEPTED:
                        failure_code = screen_code
                    else:
                        try:
                            _apply_entries_to_d6(d6_path, entries)
                        except Exception:
                            failure_code = REMOTE_APPLY_FAILED
    finally:
        try:
            if remote_dir is not None and not removed_by_step:
                try:
                    rem = remote_run_dir.remove(
                        user=entry['user'],
                        host=entry['host'],
                        directory=remote_dir,
                        timeout=timeout,
                        base=effective_base,
                        transport=dir_transport,
                    )
                except Exception:
                    removal_state = remote_run_dir.HOST_FAILED
                    removal_confirmed = False
                else:
                    if rem.get('ok') and rem.get('state') in ('REMOVED', 'ALREADY_GONE'):
                        removal_state = rem['state']
                        removal_confirmed = True
                    else:
                        removal_state = rem.get('code', remote_run_dir.HOST_FAILED)
                        removal_confirmed = False
            if hold_persisted:
                if cleanup_uncertain and launch_record_path is not None:
                    claim_state, launch_boot_id = _attempt_cancel_claim(
                        host=entry['host'],
                        user=entry['user'],
                        port=effective_port,
                        launch_record_path=launch_record_path,
                        timeout=timeout,
                        process_transport=process_transport,
                        use_user_ssh_config=entry.get('ssh_config', False),
                    )
                    if claim_state != 'CANCELLED':
                        # The host holds a launch decision, or its launch
                        # record could not be read: never proof of a non-launch.
                        call_launch_states.append(LAUNCH_STATE_UNCERTAIN)
                    confirmed_end = claim_state == 'CANCELLED' or (
                        claim_state == 'LAUNCHED' and _wait_for_host_hold_clearance(
                            host=entry['host'],
                            user=entry['user'],
                            port=effective_port,
                            launch_record_path=launch_record_path,
                            timeout=timeout,
                            process_transport=process_transport,
                            use_user_ssh_config=entry.get('ssh_config', False),
                        )
                    )
                    if confirmed_end:
                        try:
                            _clear_host_hold(host_key, place)
                            cleanup_uncertain = False
                            if failure_code is None:
                                failure_code = last_runner_error_code or REMOTE_CALLER_FAILED
                        except OSError:
                            cleanup_uncertain = True
                    else:
                        hold_metadata: dict[str, Any] = {
                            'host': host_key,
                            'user': entry['user'],
                            'remote_dir': remote_dir,
                            'base': effective_base,
                            'launch_record_path': launch_record_path,
                        }
                        if claim_state == 'LAUNCHED' and launch_boot_id is not None:
                            hold_metadata['boot_id'] = launch_boot_id
                        try:
                            _persist_host_hold(host_key, hold_metadata, place=place)
                        except OSError:
                            pass
                elif cleanup_uncertain:
                    try:
                        _persist_host_hold(
                            host_key,
                            {
                                'host': host_key,
                                'user': entry['user'],
                                'remote_dir': remote_dir,
                                'base': effective_base,
                                'launch_record_path': launch_record_path,
                            },
                            place=place,
                        )
                    except OSError:
                        pass
                else:
                    try:
                        _clear_host_hold(host_key, place)
                    except OSError:
                        cleanup_uncertain = True
        finally:
            for held_fd in lock_fds[1:]:
                _release_host_lock(host_key, held_fd, place)
            _release_host_gate(host_key, lock_fds[0], shared=place is not None)

    if pm_run is not None and pm_run.requested:
        pm_run.process_ended = not cleanup_uncertain
        pm_run.proven = pm_run.process_ended and removal_confirmed
        if pm_run.proven:
            failure_code = developer_run_stop.STOPPED
    launch_state = _combined_launch_state(call_launch_states)
    log_text = ''
    if cli == 'agy' and last_log_bytes is not None:
        if agy_prompt_bytes:
            # The CLI's log may echo its arguments; the returned log never
            # carries the prompt.
            last_log_bytes = last_log_bytes.replace(agy_prompt_bytes, b'')
            if len(last_log_bytes) > remote_run_process.MAX_AGY_LOG_BYTES:
                last_log_bytes = last_log_bytes[:remote_run_process.MAX_AGY_LOG_BYTES]
        log_text = last_log_bytes.decode('utf-8', 'replace')
    log_extra = {**practice_extra, **({'log': log_text} if cli == 'agy' else {})}
    if requests is not None:
        log_extra['test_requests'] = {'count': requests.count, 'results': list(requests.results)}
    if (cli in _SANDBOX_EVIDENCE_CLIS and last_sandbox_evidence is not None and
            launch_state != LAUNCH_STATE_NOT_LAUNCHED):
        # #4139: carried only; nothing decides anything from it.
        log_extra[SANDBOX_EVIDENCE_KEY] = last_sandbox_evidence
    boundary_unproved_extra = {}
    if (valid_required_points is not None and failure_code == REMOTE_BOUNDARY_UNPROVED and
            last_sandbox_evidence is not None):
        # #4202: the one not-launched result that keeps the probe's evidence,
        # so the decision record can show what the host found. It is used
        # only when this code is the result's own code (below).
        boundary_unproved_extra[SANDBOX_EVIDENCE_KEY] = last_sandbox_evidence
    if cleanup_uncertain:
        return {
            'ok': False,
            'code': REMOTE_PROCESS_CLEANUP_UNCONFIRMED,
            'removal': removal_state,
            'removal_confirmed': removal_confirmed,
            'process_cleanup_confirmed': False,
            'underlying_code': failure_code,
            'launch_state': launch_state,
            **log_extra,
        }
    if not removal_confirmed:
        return {
            'ok': False,
            'code': REMOTE_REMOVAL_UNCONFIRMED,
            'removal': removal_state,
            'removal_confirmed': False,
            'process_cleanup_confirmed': True,
            'underlying_code': failure_code,
            'launch_state': launch_state,
            **log_extra,
        }
    if failure_code is not None:
        return {
            'ok': False,
            'code': failure_code,
            'removal': removal_state,
            'removal_confirmed': True,
            'process_cleanup_confirmed': True,
            'launch_state': launch_state,
            **stop_extra,
            **log_extra,
            **boundary_unproved_extra,
        }
    return {
        'ok': True,
        'code': REMOTE_RUN_ACCEPTED,
        'result': caller_result,
        'applied_paths': accepted_paths,
        'removal': removal_state,
        'removal_confirmed': True,
        'process_cleanup_confirmed': True,
        'launch_state': launch_state,
        **log_extra,
    }
