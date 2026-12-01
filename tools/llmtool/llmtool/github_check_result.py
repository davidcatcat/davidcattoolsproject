"""Pure result selection for one GitHub exact-head check run (#2793 A13.2).

The GitHub execution mode needs the counterpart of the local check runner:
given GitHub's parsed check-runs listing for one commit, select the newest run
of the configured check name that belongs to the expected head and trusted
Actions app, then map it to PASS, FAIL, PENDING or NOT_RUN.

This is a pure module: it performs no network, file, Git or ``gh`` access.
Refusals carry a fixed upper-case code and never include an input value.
"""

from typing import NamedTuple, Optional

__all__ = [
    'CHECK_RESULT_FAIL',
    'CHECK_RESULT_NOT_RUN',
    'CHECK_RESULT_PASS',
    'CHECK_RESULT_PENDING',
    'CheckResult',
    'GITHUB_CHECK_RESULT_INCOMPLETE',
    'GITHUB_CHECK_RESULT_INVALID',
    'GithubCheckResultError',
    'check_result',
]

CHECK_RESULT_PASS = 'PASS'
CHECK_RESULT_FAIL = 'FAIL'
CHECK_RESULT_PENDING = 'PENDING'
CHECK_RESULT_NOT_RUN = 'NOT_RUN'

GITHUB_CHECK_RESULT_INCOMPLETE = 'GITHUB_CHECK_RESULT_INCOMPLETE'
GITHUB_CHECK_RESULT_INVALID = 'GITHUB_CHECK_RESULT_INVALID'

_REFUSAL_CODES = frozenset((
    GITHUB_CHECK_RESULT_INCOMPLETE,
    GITHUB_CHECK_RESULT_INVALID,
))

_COMPLETED = 'completed'
_PENDING_STATUSES = frozenset(
    ('queued', 'in_progress', 'waiting', 'requested', 'pending'),
)

_PASS_CONCLUSIONS = frozenset(('success',))
_FAIL_CONCLUSIONS = frozenset(('failure', 'timed_out'))
_NOT_RUN_CONCLUSIONS = frozenset((
    'skipped', 'neutral', 'cancelled', 'stale', 'action_required',
))
_KNOWN_CONCLUSIONS = _PASS_CONCLUSIONS | _FAIL_CONCLUSIONS | _NOT_RUN_CONCLUSIONS

_HEX = frozenset('0123456789abcdef')


class GithubCheckResultError(ValueError):
    """Refusal raised for an incomplete listing or malformed input.

    Carries a fixed upper-case refusal code and never includes any offending
    caller value in the exception message or attributes.
    """

    def __init__(self, code):
        if type(code) is not str or code not in _REFUSAL_CODES:
            code = GITHUB_CHECK_RESULT_INVALID
        self.code = code
        super().__init__(code)


class CheckResult(NamedTuple):
    """The mapped result and the id of the run it came from, if any."""

    status: str
    run_id: Optional[int]


def _invalid():
    return GithubCheckResultError(GITHUB_CHECK_RESULT_INVALID)


def _valid_sha(value):
    return (type(value) is str and len(value) == 40 and
            all(character in _HEX for character in value))


def _runs(listing):
    """Validate the listing envelope and return its check-run items."""
    if type(listing) is not dict:
        raise _invalid()
    runs = listing.get('check_runs')
    total_count = listing.get('total_count')
    if type(total_count) is not int or total_count < 0 or type(runs) is not list:
        raise _invalid()
    if total_count != len(runs):
        raise GithubCheckResultError(GITHUB_CHECK_RESULT_INCOMPLETE)
    return runs


def _identity(item, check_name, head_sha, app_id):
    """Return ``(id, item)`` for a relevant run, or None for another app/head.

    A malformed item that could be evidence for this check refuses; a run that
    is provably for another head or another app is ignored.
    """
    if type(item) is not dict:
        raise _invalid()
    name = item.get('name')
    run_head = item.get('head_sha')
    if type(name) is not str or not name or type(run_head) is not str:
        raise _invalid()
    if name != check_name or run_head != head_sha:
        return None
    app = item.get('app')
    if type(app) is not dict or type(app.get('id')) is not int:
        raise _invalid()
    if app['id'] != app_id:
        return None
    run_id = item.get('id')
    status = item.get('status')
    if type(run_id) is not int or run_id < 1 or type(status) is not str:
        raise _invalid()
    return run_id, item


def _status_for(item):
    """Map the newest matching run to PASS, FAIL, PENDING or NOT_RUN."""
    status = item['status']
    if status in _PENDING_STATUSES:
        return CHECK_RESULT_PENDING
    if status != _COMPLETED:
        raise _invalid()
    conclusion = item.get('conclusion')
    if type(conclusion) is not str or conclusion not in _KNOWN_CONCLUSIONS:
        raise _invalid()
    if conclusion in _PASS_CONCLUSIONS:
        return CHECK_RESULT_PASS
    if conclusion in _FAIL_CONCLUSIONS:
        return CHECK_RESULT_FAIL
    return CHECK_RESULT_NOT_RUN


def check_result(listing, check_name, head_sha, app_id):
    """Return the result of one exact-name, exact-head, exact-app check.

    ``listing`` is GitHub's parsed check-runs JSON object for ``head_sha``.
    ``app_id`` is the trusted GitHub Actions app id.  Runs from another app or
    another head are ignored, and the newest matching run decides.  A listing
    whose ``total_count`` differs from its item count refuses with
    ``GITHUB_CHECK_RESULT_INCOMPLETE``; malformed input refuses with
    ``GITHUB_CHECK_RESULT_INVALID``.
    """
    if (type(check_name) is not str or not check_name or check_name.isspace() or
            not _valid_sha(head_sha) or
            type(app_id) is not int or app_id < 1):
        raise _invalid()

    matching = []
    for item in _runs(listing):
        selected = _identity(item, check_name, head_sha, app_id)
        if selected is not None:
            matching.append(selected)

    if not matching:
        return CheckResult(CHECK_RESULT_NOT_RUN, None)

    matching.sort(key=lambda pair: pair[0])
    newest_id, newest = matching[-1]
    if len(matching) > 1 and matching[-2][0] == newest_id:
        raise _invalid()
    return CheckResult(_status_for(newest), newest_id)
