"""Pure binding of one GitHub check run to its push workflow run (#3560).

A check run that names a commit does not prove that the workflow tested that
commit: a run started by a pull request event tests a merge of the branch with
its base.  Given GitHub's parsed check-run object and GitHub's parsed
workflow-runs listing for that check run's check suite, this module answers
whether the check is bound to the expected commit, repository and configured
workflow, started by a push event, or refuses with one fixed code.

This is a pure module: it performs no network, file, Git, ``gh`` or
environment access and uses only the standard library.  The single public
entry, :func:`run_binding`, never raises: for any input it returns either
``GITHUB_RUN_BOUND`` or one fixed upper-case refusal code, and never an input
value.
"""

import re

__all__ = [
    'GITHUB_RUN_BINDING_AMBIGUOUS',
    'GITHUB_RUN_BINDING_APP_MISMATCH',
    'GITHUB_RUN_BINDING_CHECK_HEAD_MISMATCH',
    'GITHUB_RUN_BINDING_EVENT_NOT_PUSH',
    'GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH',
    'GITHUB_RUN_BINDING_INCOMPLETE',
    'GITHUB_RUN_BINDING_INVALID',
    'GITHUB_RUN_BINDING_NO_RUN',
    'GITHUB_RUN_BINDING_REPOSITORY_MISMATCH',
    'GITHUB_RUN_BINDING_RUN_HEAD_MISMATCH',
    'GITHUB_RUN_BINDING_SUITE_MISMATCH',
    'GITHUB_RUN_BINDING_WORKFLOW_MISMATCH',
    'GITHUB_RUN_BOUND',
    'REFUSAL_CODES',
    'run_binding',
]

GITHUB_RUN_BOUND = 'GITHUB_RUN_BOUND'

# Malformed input of any type or shape, including the expected values.
GITHUB_RUN_BINDING_INVALID = 'GITHUB_RUN_BINDING_INVALID'
# The check run names another commit.
GITHUB_RUN_BINDING_CHECK_HEAD_MISMATCH = 'GITHUB_RUN_BINDING_CHECK_HEAD_MISMATCH'
# The check run comes from another app.
GITHUB_RUN_BINDING_APP_MISMATCH = 'GITHUB_RUN_BINDING_APP_MISMATCH'
# The workflow-runs listing's total_count differs from its item count.
GITHUB_RUN_BINDING_INCOMPLETE = 'GITHUB_RUN_BINDING_INCOMPLETE'
# The listing holds no workflow run.
GITHUB_RUN_BINDING_NO_RUN = 'GITHUB_RUN_BINDING_NO_RUN'
# The listing holds more than one workflow run.
GITHUB_RUN_BINDING_AMBIGUOUS = 'GITHUB_RUN_BINDING_AMBIGUOUS'
# The workflow run owns another check suite.
GITHUB_RUN_BINDING_SUITE_MISMATCH = 'GITHUB_RUN_BINDING_SUITE_MISMATCH'
# The workflow run names another commit.
GITHUB_RUN_BINDING_RUN_HEAD_MISMATCH = 'GITHUB_RUN_BINDING_RUN_HEAD_MISMATCH'
# The workflow run was started by an event other than push.  This is not a
# mismatch: the tested revision is not verified for that trigger.
GITHUB_RUN_BINDING_EVENT_NOT_PUSH = 'GITHUB_RUN_BINDING_EVENT_NOT_PUSH'
# The workflow run's workflow path is not the configured path.
GITHUB_RUN_BINDING_WORKFLOW_MISMATCH = 'GITHUB_RUN_BINDING_WORKFLOW_MISMATCH'
# The workflow run's repository is not the expected repository.
GITHUB_RUN_BINDING_REPOSITORY_MISMATCH = 'GITHUB_RUN_BINDING_REPOSITORY_MISMATCH'
# The workflow run's head repository is not the expected repository.
GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH = (
    'GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH'
)

REFUSAL_CODES = frozenset((
    GITHUB_RUN_BINDING_INVALID,
    GITHUB_RUN_BINDING_CHECK_HEAD_MISMATCH,
    GITHUB_RUN_BINDING_APP_MISMATCH,
    GITHUB_RUN_BINDING_INCOMPLETE,
    GITHUB_RUN_BINDING_NO_RUN,
    GITHUB_RUN_BINDING_AMBIGUOUS,
    GITHUB_RUN_BINDING_SUITE_MISMATCH,
    GITHUB_RUN_BINDING_RUN_HEAD_MISMATCH,
    GITHUB_RUN_BINDING_EVENT_NOT_PUSH,
    GITHUB_RUN_BINDING_WORKFLOW_MISMATCH,
    GITHUB_RUN_BINDING_REPOSITORY_MISMATCH,
    GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH,
))

_PUSH_EVENT = 'push'
_HEX = frozenset('0123456789abcdef')
_REPOSITORY_RE = re.compile(r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}')
_WORKFLOW_PATH_RE = re.compile(r'\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml')


class _Refusal(Exception):
    """Internal carrier of one fixed refusal code; never leaves the module."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _invalid():
    return _Refusal(GITHUB_RUN_BINDING_INVALID)


def _is_sha(value):
    return (type(value) is str and len(value) == 40 and
            all(character in _HEX for character in value))


def _is_id(value):
    return type(value) is int and value >= 1


def _is_repository(value):
    return (type(value) is str and
            _REPOSITORY_RE.fullmatch(value) is not None and
            '..' not in value.split('/'))


def _is_workflow_path(value):
    return type(value) is str and _WORKFLOW_PATH_RE.fullmatch(value) is not None


def _object(value):
    if type(value) is not dict:
        raise _invalid()
    return value


def _nested_id(item, key):
    nested = _object(item.get(key))
    value = nested.get('id')
    if not _is_id(value):
        raise _invalid()
    return value


def _full_name(item, key):
    nested = _object(item.get(key))
    value = nested.get('full_name')
    if type(value) is not str or not value:
        raise _invalid()
    return value


def _check_suite_id(check_run, head_sha, app_id):
    """Validate the check run, compare head and app, return its suite id."""
    check_run = _object(check_run)
    run_head = check_run.get('head_sha')
    if not _is_sha(run_head):
        raise _invalid()
    run_app = _nested_id(check_run, 'app')
    suite_id = _nested_id(check_run, 'check_suite')
    if run_head != head_sha:
        raise _Refusal(GITHUB_RUN_BINDING_CHECK_HEAD_MISMATCH)
    if run_app != app_id:
        raise _Refusal(GITHUB_RUN_BINDING_APP_MISMATCH)
    return suite_id


def _only_workflow_run(listing):
    """Validate the listing envelope and return its single workflow run."""
    listing = _object(listing)
    total_count = listing.get('total_count')
    runs = listing.get('workflow_runs')
    if type(total_count) is not int or total_count < 0 or type(runs) is not list:
        raise _invalid()
    if total_count != len(runs):
        raise _Refusal(GITHUB_RUN_BINDING_INCOMPLETE)
    if not runs:
        raise _Refusal(GITHUB_RUN_BINDING_NO_RUN)
    if len(runs) > 1:
        raise _Refusal(GITHUB_RUN_BINDING_AMBIGUOUS)
    return _object(runs[0])


def _bind(check_run, listing, repository, head_sha, workflow_path, app_id):
    if (not _is_repository(repository) or not _is_sha(head_sha) or
            not _is_workflow_path(workflow_path) or not _is_id(app_id)):
        raise _invalid()

    suite_id = _check_suite_id(check_run, head_sha, app_id)
    run = _only_workflow_run(listing)

    run_suite = run.get('check_suite_id')
    run_head = run.get('head_sha')
    event = run.get('event')
    path = run.get('path')
    if (not _is_id(run_suite) or not _is_sha(run_head) or
            type(event) is not str or not event or
            type(path) is not str or not path):
        raise _invalid()
    run_repository = _full_name(run, 'repository')
    run_head_repository = _full_name(run, 'head_repository')

    if run_suite != suite_id:
        raise _Refusal(GITHUB_RUN_BINDING_SUITE_MISMATCH)
    if run_head != head_sha:
        raise _Refusal(GITHUB_RUN_BINDING_RUN_HEAD_MISMATCH)
    if event != _PUSH_EVENT:
        raise _Refusal(GITHUB_RUN_BINDING_EVENT_NOT_PUSH)
    if path != workflow_path:
        raise _Refusal(GITHUB_RUN_BINDING_WORKFLOW_MISMATCH)
    if run_repository != repository:
        raise _Refusal(GITHUB_RUN_BINDING_REPOSITORY_MISMATCH)
    if run_head_repository != repository:
        raise _Refusal(GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH)
    return GITHUB_RUN_BOUND


def run_binding(check_run, listing, repository, head_sha, workflow_path, app_id):
    """Return ``GITHUB_RUN_BOUND`` or one fixed refusal code; never raise.

    ``check_run`` is GitHub's parsed check-run object (``head_sha``,
    ``app.id``, ``check_suite.id``).  ``listing`` is GitHub's parsed
    workflow-runs listing for that check run's check suite (``total_count``,
    ``workflow_runs``).  ``repository`` is the expected ``owner/name``,
    ``head_sha`` the expected full lower-case commit, ``workflow_path`` the
    configured ``.github/workflows/...`` path and ``app_id`` the trusted
    GitHub Actions app id.

    The answer is ``GITHUB_RUN_BOUND`` only when the check run names the
    expected commit and app, the listing is complete and holds exactly one
    workflow run that owns the check run's check suite, and that run names the
    expected commit, was started by a push event, has the configured workflow
    path, and has the expected repository as both repository and head
    repository.  A non-push run refuses with ``GITHUB_RUN_BINDING_EVENT_NOT_PUSH``.
    Malformed input refuses with ``GITHUB_RUN_BINDING_INVALID``.  The answer is
    always one of the module's constants and never carries an input value.
    """
    try:
        answer = _bind(check_run, listing, repository, head_sha, workflow_path,
                       app_id)
    except _Refusal as refusal:
        answer = refusal.code
    except Exception:  # Fail closed: no other exception leaves the module.
        return GITHUB_RUN_BINDING_INVALID
    if answer == GITHUB_RUN_BOUND or answer in REFUSAL_CODES:
        return answer
    return GITHUB_RUN_BINDING_INVALID
