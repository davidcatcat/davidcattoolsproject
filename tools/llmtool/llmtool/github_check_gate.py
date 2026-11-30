"""Build merge-gate evidence from one GitHub exact-head check result (#2793 A13.2).

The merge-gate decision model in :mod:`llmtool.merge_gate_decision` accepts
``RequiredCheckEvidence``.  This module turns the result of
:func:`llmtool.github_check_result.check_result` for one configured check into
that evidence, recording the ``github`` execution mode and the exact project
and head bindings.

This is a pure module: it performs no network, file, Git or ``gh`` access.  It
never raises for a refused or malformed input; such inputs become a
fail-closed evidence state using the merge gate's existing state words.
"""

from .github_check_result import (
    CHECK_RESULT_FAIL,
    CHECK_RESULT_NOT_RUN,
    CHECK_RESULT_PASS,
    CHECK_RESULT_PENDING,
    CheckResult,
    GithubCheckResultError,
)
from .merge_gate_decision import (
    ConfiguredCheck,
    RequiredCheckEvidence,
    TestOutcome,
)

__all__ = [
    'GITHUB_MODE',
    'github_required_check_evidence',
]

GITHUB_MODE = 'github'

# Merge-gate evidence state words (see ``merge_gate_decision``).  The result
# states below are the only ones a successful GitHub check result can produce.
_STATE_BY_RESULT = {
    CHECK_RESULT_PASS: 'passed',
    CHECK_RESULT_FAIL: 'failed',
    CHECK_RESULT_PENDING: 'pending',
    CHECK_RESULT_NOT_RUN: 'missing',
}

# Fail-closed states.  Each is an existing blocking state word in the merge
# gate, and none of them can be read as a passing check.
_MISMATCHED = 'mismatched'
_RESULT_UNAVAILABLE = 'unavailable'
_EVIDENCE_UNKNOWN = 'unknown'

_HEX = frozenset('0123456789abcdef')


def _is_exact_nonempty_str(value):
    return type(value) is str and bool(value) and value == value.strip()


def _is_full_head(value):
    return (type(value) is str and len(value) == 40 and
            all(character in _HEX for character in value))


def _fail_closed(name, state):
    """Return evidence that blocks the gate without carrying caller values."""
    safe_name = name if type(name) is str else ''
    return RequiredCheckEvidence(name=safe_name, state=state)


def _configured_name(configured_check):
    if isinstance(configured_check, ConfiguredCheck):
        return configured_check.name
    return ''


def github_required_check_evidence(
    *,
    project,
    head,
    configured_check,
    check_result,
):
    """Return merge-gate evidence for one configured GitHub check.

    ``configured_check`` is a :class:`llmtool.merge_gate_decision.ConfiguredCheck`
    whose mode is ``github``.  ``check_result`` is the value returned by
    :func:`llmtool.github_check_result.check_result` for that check name, head
    and app, or the :class:`GithubCheckResultError` refusal raised for it.

    PASS maps to ``passed``, FAIL to ``failed``, PENDING to ``pending`` and
    NOT_RUN to ``missing`` (never ``passed``).  A non-GitHub mode, a head that
    is not 40 lowercase hexadecimal characters, or a check result refusal
    returns a fail-closed evidence state instead.  No exception is raised.

    The merge gate requires non-empty selected tests and test outcomes for a
    passing check (``merge_gate_decision._check_test_selection_and_outcomes``),
    so a passing result maps each configured test to the result-derived
    ``passed`` outcome.  No outcome is invented for a non-passing result.
    """
    name = _configured_name(configured_check)

    if (not isinstance(configured_check, ConfiguredCheck) or
            not _is_exact_nonempty_str(name)):
        return _fail_closed(name, _EVIDENCE_UNKNOWN)

    if configured_check.mode != GITHUB_MODE:
        return _fail_closed(name, _MISMATCHED)

    if not _is_exact_nonempty_str(project) or not _is_full_head(head):
        return _fail_closed(name, _MISMATCHED)

    if isinstance(check_result, GithubCheckResultError):
        return _fail_closed(name, _RESULT_UNAVAILABLE)

    if not isinstance(check_result, CheckResult):
        return _fail_closed(name, _EVIDENCE_UNKNOWN)

    state = _STATE_BY_RESULT.get(check_result.status)
    if state is None:
        return _fail_closed(name, _EVIDENCE_UNKNOWN)

    selected_tests = None
    test_outcomes = None
    if state == 'passed':
        tests = configured_check.tests
        if (not isinstance(tests, (tuple, list)) or not tests or
                any(not _is_exact_nonempty_str(test) for test in tests)):
            return _fail_closed(name, _EVIDENCE_UNKNOWN)
        selected_tests = tuple(tests)
        test_outcomes = tuple(
            TestOutcome(name=test, outcome=state) for test in tests
        )

    return RequiredCheckEvidence(
        name=name,
        state=state,
        project=project,
        head=head,
        recorded_mode=GITHUB_MODE,
        selected_tests=selected_tests,
        test_outcomes=test_outcomes,
    )
