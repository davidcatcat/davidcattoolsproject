"""Explicit backend selection for pre-review self-development exact-head tests.

Issue #3560 section 4, slice S1 (ruling R1): task advance reads at most one
validated setting naming either the existing ``ssh`` backend (default when no
setting file is present) or the existing ``ci`` backend.

#4203 decision B: the backend values are the place kinds ``ssh``, ``ci`` and
``local``. An attempt recorded under an old value is named with the matching
new value by ``attempt_backend``; nothing else reads an old value.

Slice S2 (ruling R5): a third backend, ``local``, runs the exact-head tests on
the user's own machine. It is accepted only when the same setting also holds
``"local_risk_acknowledged": true``; ``local`` without it, the acknowledgement
with any other value, or the acknowledgement next to any other backend is the
existing invalid-setting refusal. Nothing selects ``local`` by itself.

#3657: the setting has no SSH busy limit any more. An SSH test that finds its
place busy waits its turn, so a busy outcome never stops a head. A file that still
carries the former ``ec2_busy_limit`` key is accepted and the key is ignored.

#4203: the old file no longer chooses the exact-head test place. The
deployment setting (deployment.json ``tests.exact_head``) chooses it. When
that setting gives no choice, the default place is used if the old file is
absent; if the old file is present, in any shape, ``read_setting`` refuses
with ``SELFDEV_TEST_BACKEND_FILE_RETIRED``.
"""

from pathlib import Path

from .errors import LLMToolError

__all__ = (
    'BACKEND_SSH',
    'BACKEND_CI',
    'BACKEND_LOCAL',
    'DEFAULT_BACKEND',
    'HOSTED_UNAVAILABLE_CODES',
    'HOSTED_UNAVAILABLE_LIMIT',
    'LOCAL_OUTCOME_CODE_PREFIX',
    'LOCAL_RISK_KEY',
    'RETIRED_FILE_MESSAGE',
    'SELFDEV_TEST_BACKEND_FILE_RETIRED',
    'SELFDEV_TEST_BACKEND_INVALID',
    'SelfdevTestBackendError',
    'SelfdevTestBackendFileRetired',
    'attempt_backend',
    'default_config_path',
    'is_hosted_backend',
    'is_local_backend',
    'read_backend',
    'read_setting',
    'read_unpaired_setting',
    'switch_to_hosted_instruction',
    'switch_to_ssh_instruction',
)

BACKEND_SSH = 'ssh'
BACKEND_CI = 'ci'
# #3560 slice S2 (R5): the same value as selfdev_local_check.BACKEND_LOCAL.
BACKEND_LOCAL = 'local'
DEFAULT_BACKEND = BACKEND_SSH
# attempt_backend takes an explicit "backend" key only for these two, as in S1.
_ATTEMPT_NAMED_BACKENDS = frozenset((BACKEND_SSH, BACKEND_CI))
# #4203 decision B: an attempt recorded before the neutral values may still
# name an old value; it is answered with the matching new value. Only
# attempt_backend reads these.
_OLD_ATTEMPT_BACKENDS = {'ec2': BACKEND_SSH, 'github-hosted': BACKEND_CI}
# #3560 slice S2 (R5): the explicit acknowledgement of the local risk. Only the
# JSON value true next to "backend": "local" is accepted.
LOCAL_RISK_KEY = 'local_risk_acknowledged'
# Every outcome code of a local attempt starts with this prefix (the codes of
# selfdev_local_check and those remote_test adds for local attempts).
LOCAL_OUTCOME_CODE_PREFIX = 'SELFDEV_LOCAL_'
# #3560 slice S1 (R3): hosted outcomes meaning the run could not be confirmed as
# started or stayed pending. Like an unreachable SSH place, the first one is
# rerun on the same commit and the second waits with an Owner notice.
HOSTED_UNAVAILABLE_CODES = frozenset((
    'HOSTED_DISPATCH_UNCONFIRMED',
    'HOSTED_PENDING',
    'HOSTED_RATE_LIMITED',
    'HOSTED_START_REFUSED',
))
HOSTED_UNAVAILABLE_LIMIT = 2

SELFDEV_TEST_BACKEND_INVALID = 'SELFDEV_TEST_BACKEND_INVALID'
# #4203: the old file is present while the deployment setting gives no choice.
SELFDEV_TEST_BACKEND_FILE_RETIRED = 'SELFDEV_TEST_BACKEND_FILE_RETIRED'
RETIRED_FILE_MESSAGE = (
    'The old test backend file is no longer read and does not choose the '
    'exact-head test place. places.json and deployment.json are needed: choose '
    'it in deployment.json tests.exact_head, with the place in places.json '
    '(see docs/guides/settings-pair-move-procedure.md in the llmtool '
    'development repository). Then run task advance again.')


class SelfdevTestBackendError(LLMToolError):
    """Refusal raised when the self-development test backend setting is invalid."""

    CODE = SELFDEV_TEST_BACKEND_INVALID
    code = SELFDEV_TEST_BACKEND_INVALID

    def __init__(self):
        super().__init__(SELFDEV_TEST_BACKEND_INVALID)


class SelfdevTestBackendFileRetired(SelfdevTestBackendError):
    """#4203: refusal raised when the old file is present without a deployment choice.

    A subclass, so every caller that stops on an invalid setting also stops
    here, with this code. ``message`` names the way forward.
    """

    CODE = SELFDEV_TEST_BACKEND_FILE_RETIRED
    code = SELFDEV_TEST_BACKEND_FILE_RETIRED
    message = RETIRED_FILE_MESSAGE

    def __init__(self):
        LLMToolError.__init__(self, SELFDEV_TEST_BACKEND_FILE_RETIRED)


def default_config_path():
    """Return the user-level configuration file path for self-dev test backend."""
    return Path.home() / '.config' / 'llmtool' / 'selfdev-test-backend.json'


def is_hosted_backend(backend):
    """Return True when ``backend`` selects the ``ci`` place."""
    return type(backend) is str and backend == BACKEND_CI


def is_local_backend(backend):
    """Return True when ``backend`` selects the user's own machine (#3560 S2)."""
    return type(backend) is str and backend == BACKEND_LOCAL


def _paired(config_path):
    from . import test_place_selection
    return test_place_selection.read(config_path)


def switch_to_hosted_instruction(config_path=None):
    """Return the user instruction for explicitly selecting the hosted backend.

    #4203: the deployment setting is named in every case, never the old file.
    ``config_path`` is accepted for existing callers and is not read.
    """
    return ('Select the GitHub-hosted workflow first in deployment.json '
            'tests.exact_head and run task advance again.')


def switch_to_ssh_instruction(config_path=None):
    """Return the user instruction for explicitly selecting the SSH backend.

    #4203: the deployment setting is named in every case, never the old file.
    ``config_path`` is accepted for existing callers and is not read.
    """
    return ('Select an SSH place first in deployment.json tests.exact_head '
            'and run task advance again.')


def attempt_backend(attempt):
    """Name the backend that ran one recorded exact-head test attempt.

    ``attempt`` is a remote-test receipt or outcome. An explicit ``backend``
    value of ``ssh`` or ``ci`` is used as is, and an old value (#4203) is
    answered with the matching new one; a stored attempt never carries the
    key, so a local attempt is named only by its own marks below. Otherwise
    the attempt is ``ci`` only when it carries a hosted mark: a receipt
    ``actions`` block with a positive integer ``run_id`` (the same rule the PR
    comment uses) or an outcome code starting with ``HOSTED_``. It is local
    (#3560 slice S2) when it is an outcome whose code starts with
    ``LOCAL_OUTCOME_CODE_PREFIX``, or a receipt without an ``actions`` block
    whose ``command_digest`` is the local command digest of its own
    ``source_sha`` and ``modules`` (``remote_test.local_command_digest``).
    Anything else, including every attempt recorded before backends were
    named, is reported as ``ssh``. This only names the backend; it never
    decides whether a receipt or outcome is valid.
    """
    if type(attempt) is not dict:
        return BACKEND_SSH
    named = attempt.get('backend')
    if type(named) is str and named in _ATTEMPT_NAMED_BACKENDS:
        return named
    if type(named) is str and named in _OLD_ATTEMPT_BACKENDS:
        return _OLD_ATTEMPT_BACKENDS[named]
    actions = attempt.get('actions')
    if type(actions) is dict:
        run_id = actions.get('run_id')
        if type(run_id) is int and run_id > 0:
            return BACKEND_CI
    code = attempt.get('code')
    if type(code) is str and code.startswith('HOSTED_'):
        return BACKEND_CI
    if type(code) is str and code.startswith(LOCAL_OUTCOME_CODE_PREFIX):
        return BACKEND_LOCAL
    if actions is None and _local_receipt_digest(attempt):
        return BACKEND_LOCAL
    return BACKEND_SSH


def _local_receipt_digest(receipt):
    """True when the receipt's command digest is the local one for its content."""
    digest = receipt.get('command_digest')
    if type(digest) is not str or len(digest) != 64:
        return False
    try:
        # remote_test imports this module's users; it is loaded on use only.
        from . import remote_test
        expected = remote_test.local_command_digest(
            receipt.get('source_sha'), receipt.get('modules'))
    except Exception:
        return False
    return expected is not None and expected == digest


def read_setting(config_path=None):
    """Use the checked exact-head choice, including the deployment's local consent.

    #4203: without a deployment choice this is ``read_unpaired_setting``; the
    old file never chooses the place here.
    """
    choice = _paired(config_path)
    if choice is None:
        return read_unpaired_setting(config_path)
    if is_local_backend(choice.kind):
        return {'backend': choice.kind, LOCAL_RISK_KEY: True}
    return {'backend': choice.kind}


def read_unpaired_setting(config_path=None):
    """The setting when the deployment setting gives no exact-head choice (#4203).

    Returns ``{'backend': DEFAULT_BACKEND}`` when the old file is absent. When
    it is present, in any shape (regular file, link, directory or other), raises
    :class:`SelfdevTestBackendFileRetired`; the file is never opened. When its
    presence cannot be established, raises :class:`SelfdevTestBackendError`
    with ``SELFDEV_TEST_BACKEND_INVALID``, as the old reader did. No other
    exception leaves this function.
    """
    try:
        path = default_config_path() if config_path is None else Path(config_path)
        path.lstat()
    except FileNotFoundError:
        return {'backend': DEFAULT_BACKEND}
    except Exception:
        raise SelfdevTestBackendError() from None
    raise SelfdevTestBackendFileRetired()


def read_backend(config_path=None):
    """Return the configured backend or default ``ssh``; refuse invalid settings.

    For any input, returns a known backend name or raises
    :class:`SelfdevTestBackendError` with code ``SELFDEV_TEST_BACKEND_INVALID``
    or, for a present old file without a deployment choice (#4203),
    ``SELFDEV_TEST_BACKEND_FILE_RETIRED``. No other exception leaves this function.
    """
    return read_setting(config_path)['backend']
