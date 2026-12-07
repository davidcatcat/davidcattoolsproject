"""Cooperative single-writer lease for TreeGuard (#2787 "L1 - Lease").

Lease files live in a caller-supplied directory.  Every operation takes an
exclusive operating-system file lock around its read-check-write step so two
processes cannot both acquire.  Updates are atomic and owner-only.  An expired
lease is reported but never taken over automatically.

Only the Python standard library is used, so the module does not depend on any
other TreeGuard module or on llmtool.
"""

import contextlib
import errno
import fcntl
import hmac
import json
import math
import os
import secrets
import stat
import tempfile
import time
from dataclasses import dataclass

MAGIC = 'treeguard-lease'
VERSION = 1
SUFFIX = '.lease'
LOCK_SUFFIX = '.lease.lock'
OWNER_BYTES = 32

LEASE_HELD = 'LEASE_HELD'
LEASE_EXPIRED = 'LEASE_EXPIRED'
LEASE_STALE_TOKEN = 'LEASE_STALE_TOKEN'
LEASE_STALE_GENERATION = 'LEASE_STALE_GENERATION'
LEASE_NOT_HELD = 'LEASE_NOT_HELD'
LEASE_CORRUPT = 'LEASE_CORRUPT'
LEASE_FOREIGN = 'LEASE_FOREIGN'
LEASE_INVALID_REQUEST = 'LEASE_INVALID_REQUEST'


class LeaseError(Exception):
    """A refusal carrying a stable upper-case reason."""

    def __init__(self, reason, holder=None, expires_at=None):
        self.reason = reason
        self.holder = holder
        self.expires_at = expires_at
        message = reason if holder is None else '%s (%s)' % (reason, holder)
        super().__init__(message)


@dataclass(frozen=True)
class Lease:
    owner: str
    generation: int
    holder: str
    acquired_at: float
    expires_at: float
    expired: bool = False


def _request_paths(directory, lease_name):
    if not isinstance(lease_name, str) or not lease_name:
        raise LeaseError(LEASE_INVALID_REQUEST)
    separators = [os.sep]
    if os.altsep:
        separators.append(os.altsep)
    if lease_name in ('.', '..') or '\x00' in lease_name or any(sep in lease_name for sep in separators):
        raise LeaseError(LEASE_INVALID_REQUEST)
    base = os.fspath(directory)
    if isinstance(base, bytes):
        base = os.fsdecode(base)
    if not isinstance(base, str) or not base:
        raise LeaseError(LEASE_INVALID_REQUEST)
    return (
        os.path.join(base, lease_name + SUFFIX),
        os.path.join(base, lease_name + LOCK_SUFFIX),
    )


def _validated_ttl(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LeaseError(LEASE_INVALID_REQUEST)
    try:
        value = float(value)
    except (OverflowError, ValueError) as exc:
        raise LeaseError(LEASE_INVALID_REQUEST) from exc
    if not math.isfinite(value) or value <= 0:
        raise LeaseError(LEASE_INVALID_REQUEST)
    return value


def _validated_text(value):
    if not isinstance(value, str) or not value:
        raise LeaseError(LEASE_INVALID_REQUEST)
    return value


def _validated_generation(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise LeaseError(LEASE_INVALID_REQUEST)
    return value


@contextlib.contextmanager
def _locked(lock_path):
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise LeaseError(LEASE_FOREIGN) from exc
        raise
    try:
        try:
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise LeaseError(LEASE_FOREIGN) from exc
            raise
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _fsync_directory(directory):
    flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
    try:
        descriptor = os.open(directory, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _write_record(path, record):
    directory = os.path.dirname(path) or '.'
    payload = (json.dumps(record, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
    descriptor, temporary = tempfile.mkstemp(prefix='.lease-tmp-', dir=directory)
    try:
        os.fchmod(descriptor, 0o600)
        handle = os.fdopen(descriptor, 'wb')
        descriptor = -1
        try:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            handle.close()
        os.replace(temporary, path)
        temporary = None
        _fsync_directory(directory)
    finally:
        if descriptor != -1:
            os.close(descriptor)
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def _validated_record(record):
    if not isinstance(record, dict):
        raise LeaseError(LEASE_CORRUPT)
    version = record.get('version')
    if (record.get('magic') != MAGIC or isinstance(version, bool)
            or not isinstance(version, int) or version != VERSION):
        raise LeaseError(LEASE_FOREIGN)
    owner = record.get('owner')
    generation = record.get('generation')
    holder = record.get('holder')
    acquired_at = record.get('acquired_at')
    expires_at = record.get('expires_at')
    if not isinstance(owner, str) or not owner:
        raise LeaseError(LEASE_CORRUPT)
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise LeaseError(LEASE_CORRUPT)
    if not isinstance(holder, str) or not holder:
        raise LeaseError(LEASE_CORRUPT)
    numbers = []
    for value in (acquired_at, expires_at):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise LeaseError(LEASE_CORRUPT)
        try:
            number = float(value)
        except (OverflowError, ValueError) as exc:
            raise LeaseError(LEASE_CORRUPT) from exc
        if not math.isfinite(number):
            raise LeaseError(LEASE_CORRUPT)
        numbers.append(number)
    if numbers[1] < numbers[0]:
        raise LeaseError(LEASE_CORRUPT)
    return {
        'magic': MAGIC,
        'version': VERSION,
        'owner': owner,
        'generation': generation,
        'holder': holder,
        'acquired_at': float(acquired_at),
        'expires_at': float(expires_at),
    }


def _read_record(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise LeaseError(LEASE_FOREIGN)
    if hasattr(os, 'geteuid') and info.st_uid != os.geteuid():
        raise LeaseError(LEASE_FOREIGN)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise LeaseError(LEASE_FOREIGN) from exc
        raise
    try:
        chunks = []
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(descriptor)
    try:
        record = json.loads(b''.join(chunks).decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise LeaseError(LEASE_CORRUPT) from exc
    return _validated_record(record)


def _lease_from_record(record, now):
    return Lease(
        owner=record['owner'],
        generation=record['generation'],
        holder=record['holder'],
        acquired_at=record['acquired_at'],
        expires_at=record['expires_at'],
        expired=now >= record['expires_at'],
    )


def _check_owner(record, owner, generation):
    try:
        matches = hmac.compare_digest(record['owner'], owner)
    except TypeError:
        matches = False
    if not matches:
        raise LeaseError(LEASE_STALE_TOKEN, holder=record['holder'], expires_at=record['expires_at'])
    if record['generation'] != generation:
        raise LeaseError(LEASE_STALE_GENERATION, holder=record['holder'], expires_at=record['expires_at'])


def acquire(directory, lease_name, holder, ttl_seconds):
    """Acquire a new lease and return its owner token and generation."""
    holder = _validated_text(holder)
    ttl = _validated_ttl(ttl_seconds)
    path, lock_path = _request_paths(directory, lease_name)
    with _locked(lock_path):
        record = _read_record(path)
        now = time.time()
        if record is not None:
            current = _lease_from_record(record, now)
            reason = LEASE_EXPIRED if current.expired else LEASE_HELD
            raise LeaseError(reason, holder=record['holder'], expires_at=record['expires_at'])
        record = {
            'magic': MAGIC,
            'version': VERSION,
            'owner': secrets.token_hex(OWNER_BYTES),
            'generation': 1,
            'holder': holder,
            'acquired_at': now,
            'expires_at': now + ttl,
        }
        _write_record(path, record)
        return _lease_from_record(record, now)


def renew(directory, lease_name, owner, generation, ttl_seconds):
    """Extend a held lease; the generation advances so old calls go stale."""
    owner = _validated_text(owner)
    generation = _validated_generation(generation)
    ttl = _validated_ttl(ttl_seconds)
    path, lock_path = _request_paths(directory, lease_name)
    with _locked(lock_path):
        record = _read_record(path)
        if record is None:
            raise LeaseError(LEASE_NOT_HELD)
        _check_owner(record, owner, generation)
        now = time.time()
        if now >= record['expires_at']:
            raise LeaseError(LEASE_EXPIRED, holder=record['holder'], expires_at=record['expires_at'])
        record = dict(record)
        record['generation'] = record['generation'] + 1
        record['expires_at'] = now + ttl
        _write_record(path, record)
        return _lease_from_record(record, now)


def release(directory, lease_name, owner, generation):
    """Release a lease whose token and current generation both match."""
    owner = _validated_text(owner)
    generation = _validated_generation(generation)
    path, lock_path = _request_paths(directory, lease_name)
    with _locked(lock_path):
        record = _read_record(path)
        if record is None:
            raise LeaseError(LEASE_NOT_HELD)
        _check_owner(record, owner, generation)
        try:
            os.unlink(path)
        except FileNotFoundError:
            raise LeaseError(LEASE_NOT_HELD)
        _fsync_directory(os.path.dirname(path) or '.')


def status(directory, lease_name):
    """Report the current lease, including whether it has expired."""
    path, lock_path = _request_paths(directory, lease_name)
    with _locked(lock_path):
        record = _read_record(path)
        if record is None:
            raise LeaseError(LEASE_NOT_HELD)
        return _lease_from_record(record, time.time())
