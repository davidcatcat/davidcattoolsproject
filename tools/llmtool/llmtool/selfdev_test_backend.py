"""Explicit backend selection for pre-review self-development exact-head tests.

Issue #3560 section 4, slice S1 (ruling R1): task advance reads at most one
validated setting naming either the existing EC2 SSH backend (default when no
setting file is present) or the existing GitHub-hosted backend.
"""

import json
import os
from pathlib import Path
import stat

from .errors import LLMToolError

__all__ = (
    'ALLOWED_KEYS',
    'BACKEND_EC2',
    'BACKEND_GITHUB_HOSTED',
    'DEFAULT_BACKEND',
    'DEFAULT_EC2_BUSY_LIMIT',
    'HOSTED_UNAVAILABLE_CODES',
    'HOSTED_UNAVAILABLE_LIMIT',
    'KNOWN_BACKENDS',
    'MAX_CONFIG_BYTES',
    'SELFDEV_TEST_BACKEND_INVALID',
    'SelfdevTestBackendError',
    'attempt_backend',
    'default_config_path',
    'is_hosted_backend',
    'read_backend',
    'read_setting',
    'switch_to_ec2_instruction',
    'switch_to_hosted_instruction',
)

BACKEND_EC2 = 'ec2'
BACKEND_GITHUB_HOSTED = 'github-hosted'
DEFAULT_BACKEND = BACKEND_EC2
DEFAULT_EC2_BUSY_LIMIT = 3
KNOWN_BACKENDS = frozenset((BACKEND_EC2, BACKEND_GITHUB_HOSTED))
ALLOWED_KEYS = frozenset(('backend', 'ec2_busy_limit'))
# #3560 slice S1 (R3): hosted outcomes meaning the run could not be confirmed as
# started or stayed pending. Like an unreachable EC2 runner, the first one is
# rerun on the same commit and the second waits with an Owner notice.
HOSTED_UNAVAILABLE_CODES = frozenset(('HOSTED_DISPATCH_UNCONFIRMED', 'HOSTED_PENDING'))
HOSTED_UNAVAILABLE_LIMIT = 2

MAX_CONFIG_BYTES = 4096
SELFDEV_TEST_BACKEND_INVALID = 'SELFDEV_TEST_BACKEND_INVALID'


class SelfdevTestBackendError(LLMToolError):
    """Refusal raised when the self-development test backend setting is invalid."""

    CODE = SELFDEV_TEST_BACKEND_INVALID
    code = SELFDEV_TEST_BACKEND_INVALID

    def __init__(self):
        super().__init__(SELFDEV_TEST_BACKEND_INVALID)


def default_config_path():
    """Return the user-level configuration file path for self-dev test backend."""
    return Path.home() / '.config' / 'llmtool' / 'selfdev-test-backend.json'


def is_hosted_backend(backend):
    """Return True when ``backend`` selects the GitHub-hosted runner."""
    return type(backend) is str and backend == BACKEND_GITHUB_HOSTED


def switch_to_hosted_instruction(config_path=None):
    """Return the user instruction for explicitly selecting the hosted backend."""
    path = default_config_path() if config_path is None else Path(config_path)
    return (
        f'To switch exact-head tests to the GitHub-hosted backend, set '
        f'{{"backend": "{BACKEND_GITHUB_HOSTED}"}} in {path} and run task advance again.'
    )


def switch_to_ec2_instruction(config_path=None):
    """Return the user instruction for explicitly selecting the EC2 backend."""
    path = default_config_path() if config_path is None else Path(config_path)
    return (
        f'To switch exact-head tests to the EC2 backend, set '
        f'{{"backend": "{BACKEND_EC2}"}} in {path} and run task advance again.'
    )


def attempt_backend(attempt):
    """Name the backend that ran one recorded exact-head test attempt.

    ``attempt`` is a remote-test receipt or outcome. An explicit known
    ``backend`` value is used as is. Otherwise the attempt is GitHub-hosted only
    when it carries a hosted mark: a receipt ``actions`` block with a positive
    integer ``run_id`` (the same rule the PR comment uses) or an outcome code
    starting with ``HOSTED_``. Anything else, including every attempt recorded
    before backends were named, is reported as EC2. This only names the
    backend; it never decides whether a receipt or outcome is valid.
    """
    if type(attempt) is not dict:
        return BACKEND_EC2
    named = attempt.get('backend')
    if type(named) is str and named in KNOWN_BACKENDS:
        return named
    actions = attempt.get('actions')
    if type(actions) is dict:
        run_id = actions.get('run_id')
        if type(run_id) is int and run_id > 0:
            return BACKEND_GITHUB_HOSTED
    code = attempt.get('code')
    if type(code) is str and code.startswith('HOSTED_'):
        return BACKEND_GITHUB_HOSTED
    return BACKEND_EC2


def _reject_constant(_token):
    raise ValueError('non-standard JSON constant')


def _unique_object_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('duplicate JSON key')
        obj[key] = value
    return obj


def _read_bounded_regular_file(path):
    """Read at most MAX_CONFIG_BYTES from a regular file owned by the user."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
            info.st_size > MAX_CONFIG_BYTES):
        raise SelfdevTestBackendError()

    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    fd = os.open(path, flags)
    try:
        finfo = os.fstat(fd)
        if (not stat.S_ISREG(finfo.st_mode) or finfo.st_uid != os.getuid() or
                finfo.st_dev != info.st_dev or finfo.st_ino != info.st_ino or
                finfo.st_size > MAX_CONFIG_BYTES):
            raise SelfdevTestBackendError()
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, MAX_CONFIG_BYTES + 1 - total)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_CONFIG_BYTES:
                raise SelfdevTestBackendError()
            chunks.append(chunk)
        return b''.join(chunks)
    finally:
        os.close(fd)


def read_setting(config_path=None):
    """Return the validated setting dict or raise SelfdevTestBackendError.

    Single entry validation step for ``selfdev-test-backend.json``. Returns
    ``{'backend': <str>, 'ec2_busy_limit': <int >= 1>}`` using
    ``DEFAULT_BACKEND`` (EC2) when the file is absent and
    ``DEFAULT_EC2_BUSY_LIMIT`` (3) when the file is absent or omits
    ``ec2_busy_limit``. For any other input, raises
    :class:`SelfdevTestBackendError` with code ``SELFDEV_TEST_BACKEND_INVALID``.
    No other exception leaves this function.
    """
    try:
        path = default_config_path() if config_path is None else Path(config_path)
        raw = _read_bounded_regular_file(path)
        if raw is None:
            return {
                'backend': DEFAULT_BACKEND,
                'ec2_busy_limit': DEFAULT_EC2_BUSY_LIMIT,
            }
        text = raw.decode('utf-8', 'strict')
        doc = json.loads(
            text,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_constant,
        )
        if type(doc) is not dict or 'backend' not in doc or not (set(doc) <= ALLOWED_KEYS):
            raise SelfdevTestBackendError()
        backend = doc['backend']
        if type(backend) is not str or backend not in KNOWN_BACKENDS:
            raise SelfdevTestBackendError()
        if 'ec2_busy_limit' in doc:
            busy_limit = doc['ec2_busy_limit']
            if type(busy_limit) is not int or busy_limit < 1:
                raise SelfdevTestBackendError()
        else:
            busy_limit = DEFAULT_EC2_BUSY_LIMIT
        return {
            'backend': backend,
            'ec2_busy_limit': busy_limit,
        }
    except SelfdevTestBackendError:
        raise
    except Exception:
        raise SelfdevTestBackendError() from None


def read_backend(config_path=None):
    """Return the configured backend or default EC2; refuse invalid settings.

    For any input, returns a member of ``KNOWN_BACKENDS`` or raises
    :class:`SelfdevTestBackendError` with code ``SELFDEV_TEST_BACKEND_INVALID``.
    No other exception leaves this function.
    """
    return read_setting(config_path)['backend']
