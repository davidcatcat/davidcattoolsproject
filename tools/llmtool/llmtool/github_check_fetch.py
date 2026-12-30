"""One read-only GitHub request through ``gh`` for the GitHub check reader.

``github_check_reader`` judges a check from GitHub objects that a
caller-supplied read function returns; it never reads GitHub itself.  This
module is such a read function.  :func:`fetch_check_object` makes one
``gh api --method GET`` request for one request path of a fixed form: the two
the reader asks for (a check-runs page for one exact commit and check name, and
a workflow-runs page for one check suite) and the two ``project_check_failure``
asks for (a page of the job list of one workflow run, and the log of one job).
It gives back what the reader accepts:

* the raw answer bytes when ``gh`` succeeded and the answer is within the
  caller's byte bound;
* at most ``max_bytes + 1`` bytes when the answer is larger, so it is never
  handed on whole and the reader refuses it as too large;
* ``(status, body)`` for an HTTP error answer, where ``body`` is ``None`` or a
  mapping holding only the GitHub error ``message``, so the reader can tell a
  rate limit from a permission refusal;
* or it raises :class:`GithubCheckFetchError` with one fixed UPPER_SNAKE code,
  which the reader maps to its read-failed outcome.

It only reads: any other path or any method but ``GET`` is refused before
``gh`` is started.  A request that does not end within ``TIMEOUT_SECONDS`` is
ended.  ``gh`` runs with exactly the environment mapping the caller gave and
nothing of this process's own environment, so the choice of GitHub identity is
made where this function is wired, not here.  ``gh`` refuses to print an answer
with terminal control sequences; only the request for a job log, which holds
them as a rule, tells it to print them, so a log answer is raw and its caller
must clean it.  Nothing is printed or stored,
and no error carries ``gh`` output, a header or an environment value: an
error's text is its code alone and it chains no other exception.

``project_merge_decision._github_read`` builds its GitHub read function with
:func:`github_check_read` (catching :class:`GithubCheckFetchError`), and
``github_check_reader`` does not load this module.
"""

from collections.abc import Mapping
import json
import re
import subprocess
import threading

__all__ = [
    'GITHUB_CHECK_FETCH_BOUND_INVALID',
    'GITHUB_CHECK_FETCH_ENV_INVALID',
    'GITHUB_CHECK_FETCH_METHOD_REFUSED',
    'GITHUB_CHECK_FETCH_PATH_REFUSED',
    'GITHUB_CHECK_FETCH_READ_FAILED',
    'GITHUB_CHECK_FETCH_START_FAILED',
    'GITHUB_CHECK_FETCH_TIMEOUT',
    'GithubCheckFetchError',
    'MAX_BOUND_BYTES',
    'REFUSAL_CODES',
    'TIMEOUT_SECONDS',
    'fetch_check_object',
    'github_check_read',
]

# The request path is not one of the fixed read forms.
GITHUB_CHECK_FETCH_PATH_REFUSED = 'GITHUB_CHECK_FETCH_PATH_REFUSED'
# The method is anything but a read.
GITHUB_CHECK_FETCH_METHOD_REFUSED = 'GITHUB_CHECK_FETCH_METHOD_REFUSED'
# The byte bound is not a positive int within MAX_BOUND_BYTES.
GITHUB_CHECK_FETCH_BOUND_INVALID = 'GITHUB_CHECK_FETCH_BOUND_INVALID'
# The caller's environment is not a mapping of valid text names and values.
GITHUB_CHECK_FETCH_ENV_INVALID = 'GITHUB_CHECK_FETCH_ENV_INVALID'
# gh could not be started.
GITHUB_CHECK_FETCH_START_FAILED = 'GITHUB_CHECK_FETCH_START_FAILED'
# The request did not end within TIMEOUT_SECONDS and was ended.
GITHUB_CHECK_FETCH_TIMEOUT = 'GITHUB_CHECK_FETCH_TIMEOUT'
# gh ended without a usable answer.
GITHUB_CHECK_FETCH_READ_FAILED = 'GITHUB_CHECK_FETCH_READ_FAILED'

REFUSAL_CODES = frozenset((
    GITHUB_CHECK_FETCH_PATH_REFUSED,
    GITHUB_CHECK_FETCH_METHOD_REFUSED,
    GITHUB_CHECK_FETCH_BOUND_INVALID,
    GITHUB_CHECK_FETCH_ENV_INVALID,
    GITHUB_CHECK_FETCH_START_FAILED,
    GITHUB_CHECK_FETCH_TIMEOUT,
    GITHUB_CHECK_FETCH_READ_FAILED,
))

# The fixed time one request may take, in seconds.
TIMEOUT_SECONDS = 60
# The largest byte bound a caller may give.
MAX_BOUND_BYTES = 64 * 1024 * 1024

_READ_METHOD = 'GET'
_GH = 'gh'
_CHUNK_BYTES = 64 * 1024
# gh's own error text is read only to find the HTTP status; it is never kept.
_STDERR_LIMIT_BYTES = 16 * 1024
# How long to wait for the output readers and the ended process to finish.
_JOIN_SECONDS = 5
_REAP_SECONDS = 5
# gh's exit status when it has no usable authentication.
_GH_AUTH_EXIT = 4

_NAME = r'[A-Za-z0-9_.-]{1,100}'
_REPOSITORY = rf'(?P<owner>{_NAME})/(?P<name>{_NAME})'
_PAGING = r'&per_page=[1-9][0-9]{0,2}&page=[1-9][0-9]{0,3}'
# The reader's percent-encoded check name: unreserved characters or %XX.
_QUOTED = r'(?:[A-Za-z0-9._~-]|%[0-9A-F]{2}){1,600}'
# The one form whose answer may hold terminal control sequences.
_JOB_LOG_FORM = re.compile(
    rf'repos/{_REPOSITORY}/actions/jobs/[1-9][0-9]{{0,18}}/logs\Z')
_READ_FORMS = (
    re.compile(rf'repos/{_REPOSITORY}/commits/[0-9a-f]{{40}}/check-runs'
               rf'\?filter=all&check_name={_QUOTED}{_PAGING}\Z'),
    re.compile(rf'repos/{_REPOSITORY}/actions/runs'
               rf'\?check_suite_id=[1-9][0-9]{{0,18}}{_PAGING}\Z'),
    re.compile(rf'repos/{_REPOSITORY}/actions/runs/[1-9][0-9]{{0,18}}/jobs'
               rf'\?filter=latest{_PAGING}\Z'),
    _JOB_LOG_FORM,
)
_HTTP_STATUS = re.compile(rb'\(HTTP ([1-5][0-9]{2})\)')


class GithubCheckFetchError(Exception):
    """One fixed refusal code; its text is the code and nothing else."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _allowed_path(path):
    if type(path) is not str:
        return False
    for form in _READ_FORMS:
        match = form.fullmatch(path)
        if match is None:
            continue
        return all(match.group(part) not in ('.', '..')
                   for part in ('owner', 'name'))
    return False


def _valid_bound(max_bytes):
    return type(max_bytes) is int and 1 <= max_bytes <= MAX_BOUND_BYTES


def _valid_env_text(value):
    return type(value) is str and '\0' not in value


def _copy_env(env):
    """Return a plain copy of the caller's environment, or None if invalid."""
    if not isinstance(env, Mapping):
        return None
    try:
        items = list(env.items())
    except Exception:
        return None
    copied = {}
    for key, value in items:
        if (not _valid_env_text(key) or not key or '=' in key
                or not _valid_env_text(value)):
            return None
        copied[key] = value
    return copied


class _Collector:
    """Read one output stream, keeping at most ``limit`` bytes of it."""

    def __init__(self, stream, limit, on_overflow=None):
        self._stream = stream
        self._limit = limit
        self._on_overflow = on_overflow
        self._chunks = []
        self._size = 0
        self.overflow = False
        self.failed = False

    def run(self):
        try:
            read = getattr(self._stream, 'read1', None) or self._stream.read
            while True:
                chunk = read(_CHUNK_BYTES)
                if not chunk:
                    return
                room = self._limit - self._size
                if room > 0:
                    kept = chunk[:room]
                    self._chunks.append(kept)
                    self._size += len(kept)
                if len(chunk) > room or self._size >= self._limit:
                    self.overflow = True
                    if self._on_overflow is not None:
                        # Stop reading and end gh: the rest is never taken.
                        self._on_overflow()
                        return
        except Exception:
            self.failed = True

    def data(self):
        return b''.join(self._chunks)


def _kill(process):
    try:
        process.kill()
    except Exception:
        pass


def _reap(process):
    try:
        process.wait(timeout=_REAP_SECONDS)
    except Exception:
        pass


def _close(stream):
    try:
        stream.close()
    except Exception:
        pass


def _start(popen, argv, env):
    try:
        return popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, env=env, shell=False,
                     close_fds=True)
    except Exception:
        return None


def _run_gh(popen, argv, env, max_bytes):
    """Run gh once; return ``(returncode, stdout, stderr, overflow)``.

    Raises a fixed error when gh cannot be started, does not end in time or
    its output cannot be read completely.  Errors are raised outside any
    exception handler so no other exception is chained to them.
    """
    process = _start(popen, argv, env)
    if process is None:
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_START_FAILED)

    out = _Collector(process.stdout, max_bytes + 1,
                     on_overflow=lambda: _kill(process))
    err = _Collector(process.stderr, _STDERR_LIMIT_BYTES)
    threads = [threading.Thread(target=collector.run, daemon=True)
               for collector in (out, err)]
    for thread in threads:
        thread.start()

    returncode = None
    timed_out = False
    wait_failed = False
    try:
        returncode = process.wait(timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        timed_out = True
    except Exception:
        wait_failed = True
    if timed_out or wait_failed:
        _kill(process)
        _reap(process)
    for thread in threads:
        thread.join(_JOIN_SECONDS)
    unfinished = any(thread.is_alive() for thread in threads)
    _close(process.stdout)
    _close(process.stderr)

    if out.overflow:
        return returncode, out.data(), b'', True
    if timed_out:
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_TIMEOUT)
    if (wait_failed or unfinished or out.failed or err.failed
            or type(returncode) is not int):
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_READ_FAILED)
    return returncode, out.data(), err.data(), False


def _http_status(stderr):
    found = _HTTP_STATUS.findall(stderr)
    return int(found[-1]) if found else None


def _error_body(stdout, max_bytes):
    """Return ``{'message': text}`` from a GitHub error answer, else None."""
    if len(stdout) > max_bytes:
        return None
    try:
        value = json.loads(stdout.decode('utf-8'))
    except Exception:
        return None
    if type(value) is not dict:
        return None
    message = value.get('message')
    if type(message) is not str:
        return None
    return {'message': message}


def fetch_check_object(path, max_bytes, env, *, method=_READ_METHOD,
                       popen=None):
    """Make one read-only ``gh api`` request for the GitHub check reader.

    ``path`` is a request path of one of the fixed read forms,
    ``max_bytes`` the caller's bound in bytes and ``env`` the complete
    environment ``gh`` runs in (it must name ``PATH`` if ``gh`` is to be
    found).  ``popen`` replaces ``subprocess.Popen``, for tests.

    Returns the answer bytes, a bounded prefix of ``max_bytes + 1`` bytes for
    a larger answer, or ``(status, body)`` for an HTTP error answer.  Raises
    :class:`GithubCheckFetchError` with a fixed code otherwise; a refused
    method, path, bound or environment raises before ``gh`` is started.
    """
    if type(method) is not str or method != _READ_METHOD:
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_METHOD_REFUSED)
    if not _allowed_path(path):
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_PATH_REFUSED)
    if not _valid_bound(max_bytes):
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_BOUND_INVALID)
    copied = _copy_env(env)
    if copied is None:
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_ENV_INVALID)

    escapes = (['--allow-escape-sequences']
               if _JOB_LOG_FORM.fullmatch(path) else [])
    argv = [_GH, 'api', *escapes, '--method', _READ_METHOD, path]
    returncode, stdout, stderr, overflow = _run_gh(
        popen or subprocess.Popen, argv, copied, max_bytes)
    if overflow:
        return stdout
    if returncode == 0:
        return stdout

    status = _http_status(stderr)
    if status is None and returncode == _GH_AUTH_EXIT:
        status = 401
    if status is None or status < 400:
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_READ_FAILED)
    return status, _error_body(stdout, max_bytes)


def github_check_read(env, *, popen=None):
    """Return ``read(path, max_bytes)`` for the reader, bound to ``env``.

    The environment is checked and copied once here, so a later change to the
    caller's mapping does not reach ``gh``.
    """
    copied = _copy_env(env)
    if copied is None:
        raise GithubCheckFetchError(GITHUB_CHECK_FETCH_ENV_INVALID)

    def read(path, max_bytes):
        return fetch_check_object(path, max_bytes, copied, popen=popen)

    return read
