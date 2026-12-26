"""Bounded, non-shell local check runner for A13.2 local execution mode.

Runs a single user-confirmed check command locally with:
- explicit argv list (``shell=False``),
- validated existing absolute working directory,
- positive bounded timeout with whole process-group termination on expiry,
- bounded per-stream output hashing and byte accounting (the result never holds
  output text; only a caller inside ``keep_failed_output`` gets the last bytes
  of a failed check, in an object of its own),
- explicit allowlisted environment (never inheriting the parent environment),
- standard input connected to the null device, and
- fixed upper-case refusal codes that never echo caller values.

This module never retries and never falls back to another execution mode.
"""

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
from typing import Optional

__all__ = [
    'LOCAL_CHECK_ARGV_INVALID',
    'LOCAL_CHECK_CWD_INVALID',
    'LOCAL_CHECK_ENV_INVALID',
    'LOCAL_CHECK_OUTPUT_BOUND_INVALID',
    'LOCAL_CHECK_SPAWN_FAILED',
    'LOCAL_CHECK_TIMEOUT_INVALID',
    'LOCAL_EXECUTION_MODE',
    'MAX_OUTPUT_BYTES',
    'MAX_TIMEOUT_SECONDS',
    'STATUS_EXITED',
    'STATUS_TIMEOUT',
    'FailedOutput',
    'LocalCheckError',
    'LocalCheckResult',
    'StreamDigest',
    'keep_failed_output',
    'run_local_check',
]

LOCAL_EXECUTION_MODE = 'local'

STATUS_EXITED = 'EXITED'
STATUS_TIMEOUT = 'TIMEOUT'

MAX_TIMEOUT_SECONDS = 3600.0
MAX_OUTPUT_BYTES = 16 * 1024 * 1024

_READ_CHUNK_SIZE = 8192
_POST_KILL_DRAIN_SECONDS = 2.0

LOCAL_CHECK_ARGV_INVALID = 'LOCAL_CHECK_ARGV_INVALID'
LOCAL_CHECK_CWD_INVALID = 'LOCAL_CHECK_CWD_INVALID'
LOCAL_CHECK_TIMEOUT_INVALID = 'LOCAL_CHECK_TIMEOUT_INVALID'
LOCAL_CHECK_OUTPUT_BOUND_INVALID = 'LOCAL_CHECK_OUTPUT_BOUND_INVALID'
LOCAL_CHECK_ENV_INVALID = 'LOCAL_CHECK_ENV_INVALID'
LOCAL_CHECK_SPAWN_FAILED = 'LOCAL_CHECK_SPAWN_FAILED'

_REFUSAL_CODES = frozenset((
    LOCAL_CHECK_ARGV_INVALID,
    LOCAL_CHECK_CWD_INVALID,
    LOCAL_CHECK_TIMEOUT_INVALID,
    LOCAL_CHECK_OUTPUT_BOUND_INVALID,
    LOCAL_CHECK_ENV_INVALID,
    LOCAL_CHECK_SPAWN_FAILED,
))


class LocalCheckError(ValueError):
    """Refusal raised when a local check input is invalid or cannot start.

    Carries a fixed upper-case refusal code and never includes any offending
    caller value in the exception message or attributes.
    """

    def __init__(self, code):
        if type(code) is not str or code not in _REFUSAL_CODES:
            code = LOCAL_CHECK_ARGV_INVALID
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class StreamDigest:
    """Bounded hash and byte counts for one output stream; keeps no text."""

    sha256: str
    bytes_seen: int
    bytes_read: int
    bytes_truncated: int


@dataclass(frozen=True)
class LocalCheckResult:
    """Outcome record for one confirmed local check execution."""

    status: str
    exit_code: Optional[int]
    duration_seconds: float
    stdout: StreamDigest
    stderr: StreamDigest
    execution_mode: str = LOCAL_EXECUTION_MODE

    @property
    def timed_out(self) -> bool:
        return self.status == STATUS_TIMEOUT


class FailedOutput:
    """The last raw bytes of a check that exited with a failure, in memory only.

    ``stdout`` and ``stderr`` stay ``None`` unless a check ran to its end and
    exited with a code other than zero.
    """

    def __init__(self, max_bytes):
        self.max_bytes = max_bytes
        self.stdout = None
        self.stderr = None
        self.stdout_cut = False
        self.stderr_cut = False


_FAILED_OUTPUT = ContextVar('llmtool_local_check_failed_output', default=None)


@contextmanager
def keep_failed_output(max_bytes):
    """Yield a ``FailedOutput`` filled by a failed ``run_local_check`` in this block.

    ``max_bytes`` bounds each stream. This is separate from the arguments and
    the result of ``run_local_check``, so no other caller ever gets text.
    """
    kept = FailedOutput(_validate_output_bound(max_bytes))
    reset = _FAILED_OUTPUT.set(kept)
    try:
        yield kept
    finally:
        _FAILED_OUTPUT.reset(reset)


def _validate_argv(argv):
    if not isinstance(argv, (list, tuple)) or not argv:
        raise LocalCheckError(LOCAL_CHECK_ARGV_INVALID)
    validated = []
    for item in argv:
        if type(item) is not str or not item or '\x00' in item:
            raise LocalCheckError(LOCAL_CHECK_ARGV_INVALID)
        validated.append(item)
    return validated


def _validate_cwd(cwd):
    if type(cwd) is not str and not isinstance(cwd, Path):
        raise LocalCheckError(LOCAL_CHECK_CWD_INVALID)
    cwd_str = str(cwd)
    if not cwd_str or '\x00' in cwd_str:
        raise LocalCheckError(LOCAL_CHECK_CWD_INVALID)
    if not os.path.isabs(cwd_str) or not os.path.isdir(cwd_str):
        raise LocalCheckError(LOCAL_CHECK_CWD_INVALID)
    return cwd_str


def _validate_timeout(timeout_seconds):
    if type(timeout_seconds) not in (int, float):
        raise LocalCheckError(LOCAL_CHECK_TIMEOUT_INVALID)
    try:
        value = float(timeout_seconds)
    except OverflowError:
        raise LocalCheckError(LOCAL_CHECK_TIMEOUT_INVALID) from None
    if not math.isfinite(value) or value <= 0.0 or value > MAX_TIMEOUT_SECONDS:
        raise LocalCheckError(LOCAL_CHECK_TIMEOUT_INVALID)
    return value


def _validate_output_bound(max_output_bytes):
    if type(max_output_bytes) is not int:
        raise LocalCheckError(LOCAL_CHECK_OUTPUT_BOUND_INVALID)
    if max_output_bytes < 0 or max_output_bytes > MAX_OUTPUT_BYTES:
        raise LocalCheckError(LOCAL_CHECK_OUTPUT_BOUND_INVALID)
    return max_output_bytes


def _validate_env(env):
    if not isinstance(env, Mapping):
        raise LocalCheckError(LOCAL_CHECK_ENV_INVALID)
    validated = {}
    for key, value in env.items():
        if type(key) is not str or not key or '=' in key or '\x00' in key:
            raise LocalCheckError(LOCAL_CHECK_ENV_INVALID)
        if type(value) is not str or '\x00' in value:
            raise LocalCheckError(LOCAL_CHECK_ENV_INVALID)
        validated[key] = value
    return validated


class _StreamAccumulator:
    """Incrementally hashes up to ``max_bytes`` and counts all seen bytes."""

    def __init__(self, pipe, max_bytes, tail_bytes=0):
        self._pipe = pipe
        self._max_bytes = max_bytes
        self._hasher = hashlib.sha256()
        self._seen = 0
        self._read = 0
        self._tail_bytes = tail_bytes
        self._tail = bytearray()
        self._lock = threading.Lock()

    def consume(self):
        try:
            while True:
                chunk = self._pipe.read(_READ_CHUNK_SIZE)
                if not chunk:
                    break
                chunk_len = len(chunk)
                with self._lock:
                    self._seen += chunk_len
                    remaining = self._max_bytes - self._read
                    if remaining > 0:
                        to_hash = chunk[:remaining]
                        self._hasher.update(to_hash)
                        self._read += len(to_hash)
                    if self._tail_bytes:
                        self._tail += chunk
                        del self._tail[:-self._tail_bytes]
        except (OSError, ValueError):
            pass
        finally:
            try:
                self._pipe.close()
            except OSError:
                pass

    def digest(self) -> StreamDigest:
        with self._lock:
            return StreamDigest(
                sha256=self._hasher.hexdigest(),
                bytes_seen=self._seen,
                bytes_read=self._read,
                bytes_truncated=self._seen - self._read,
            )

    def tail(self):
        """Return the last bytes and whether earlier bytes were dropped."""
        with self._lock:
            return bytes(self._tail), self._seen > len(self._tail)


def _kill_process_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _join_threads(threads, timeout_seconds):
    deadline = time.monotonic() + timeout_seconds
    for thread in threads:
        remaining = max(0.0, deadline - time.monotonic())
        thread.join(timeout=remaining)


def run_local_check(argv, cwd, timeout_seconds, max_output_bytes, env) -> LocalCheckResult:
    """Run one confirmed local check command and return a bounded result record.

    Parameters
    ----------
    argv:
        Non-empty list or tuple of non-empty ``str`` arguments. Executed with
        ``shell=False``.
    cwd:
        Absolute path (``str`` or :class:`pathlib.Path`) to an existing
        directory.
    timeout_seconds:
        Positive bounded timeout in seconds (``0 < timeout <= MAX_TIMEOUT_SECONDS``).
    max_output_bytes:
        Maximum bytes per stream to hash/retain (``0 <= max_output_bytes <= MAX_OUTPUT_BYTES``).
    env:
        Explicit mapping of allowed environment variable names to values. The
        parent environment is never inherited.
    """
    validated_argv = _validate_argv(argv)
    validated_cwd = _validate_cwd(cwd)
    validated_timeout = _validate_timeout(timeout_seconds)
    validated_bound = _validate_output_bound(max_output_bytes)
    validated_env = _validate_env(env)
    kept = _FAILED_OUTPUT.get()
    tail_bytes = 0 if kept is None else kept.max_bytes

    started = time.monotonic()
    deadline = started + validated_timeout
    try:
        proc = subprocess.Popen(
            validated_argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=validated_cwd,
            env=validated_env,
            shell=False,
            start_new_session=True,
        )
    except OSError:
        raise LocalCheckError(LOCAL_CHECK_SPAWN_FAILED) from None

    stdout_acc = _StreamAccumulator(proc.stdout, validated_bound, tail_bytes)
    stderr_acc = _StreamAccumulator(proc.stderr, validated_bound, tail_bytes)
    stdout_thread = threading.Thread(target=stdout_acc.consume, daemon=True)
    stderr_thread = threading.Thread(target=stderr_acc.consume, daemon=True)
    stdout_thread.start()
    stderr_thread.start()
    threads = (stdout_thread, stderr_thread)

    timed_out = False
    try:
        remaining = max(0.0, deadline - time.monotonic())
        exit_code = proc.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        timed_out = True
        exit_code = None
        _kill_process_group(proc.pid)
        proc.wait()

    if not timed_out:
        remaining = max(0.0, deadline - time.monotonic())
        _join_threads(threads, remaining)
        if any(thread.is_alive() for thread in threads):
            timed_out = True
            exit_code = None
            _kill_process_group(proc.pid)

    if any(thread.is_alive() for thread in threads):
        _join_threads(threads, _POST_KILL_DRAIN_SECONDS)

    duration = max(0.0, time.monotonic() - started)

    if kept is not None and not timed_out and exit_code != 0:
        kept.stdout, kept.stdout_cut = stdout_acc.tail()
        kept.stderr, kept.stderr_cut = stderr_acc.tail()

    return LocalCheckResult(
        status=STATUS_TIMEOUT if timed_out else STATUS_EXITED,
        exit_code=exit_code,
        duration_seconds=duration,
        stdout=stdout_acc.digest(),
        stderr=stderr_acc.digest(),
        execution_mode=LOCAL_EXECUTION_MODE,
    )
