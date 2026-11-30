"""#2793 A13.2: GitHub-mode check evidence for the merge gate. Pure; not wired in.

Design: docs/design/a13-test-execution-modes.md, section "Evidence binding".
The GitHub execution mode reports one configured check as one unit: the check
run named by the configured check name. Its single outcome is the result from
``llmtool.github_check_result.check_result`` for that name, exact head and app.
This module maps that result to a ``merge_gate_decision.RequiredCheckEvidence``
and requires the merged ``llmtool.evidence_binding.evidence_binding_status``
check to accept the evidence mapping before returning it.

Refusals never raise and never include a caller value in a message. They return
the merge gate's existing fail-closed state words (``unknown`` for invalid
input or an evidence-binding refusal, ``mismatched`` for a test selection that
is not exactly the check name). The function performs no file, Git, ``gh`` or
network access and is not called by any other module.
"""

from .evidence_binding import evidence_binding_status
from .github_check_result import (
    CHECK_RESULT_FAIL,
    CHECK_RESULT_NOT_RUN,
    CHECK_RESULT_PASS,
    CHECK_RESULT_PENDING,
    CheckResult,
)
from .merge_gate_decision import (
    CHECK_STATE_PASSED,
    ConfiguredCheck,
    RequiredCheckEvidence,
    TestOutcome,
)

__all__ = [
    'CHECK_STATE_FAILED',
    'CHECK_STATE_MISMATCHED',
    'CHECK_STATE_MISSING',
    'CHECK_STATE_PENDING',
    'CHECK_STATE_UNKNOWN',
    'build_required_check_evidence',
]

GITHUB_MODE = 'github'

CHECK_STATE_FAILED = 'failed'
CHECK_STATE_MISSING = 'missing'
CHECK_STATE_MISMATCHED = 'mismatched'
CHECK_STATE_PENDING = 'pending'
CHECK_STATE_UNKNOWN = 'unknown'

# state for the merge gate, outcome recorded by the evidence binding check.
# PENDING and NOT_RUN have no completed test outcome, so the binding records
# SKIP for them; neither is ever recorded as PASS.
_RESULT_MAP = {
    CHECK_RESULT_PASS: (CHECK_STATE_PASSED, 'PASS'),
    CHECK_RESULT_FAIL: (CHECK_STATE_FAILED, 'FAIL'),
    CHECK_RESULT_PENDING: (CHECK_STATE_PENDING, 'SKIP'),
    CHECK_RESULT_NOT_RUN: (CHECK_STATE_MISSING, 'SKIP'),
}

_HEX = frozenset('0123456789abcdef')


def _is_exact_name(value):
    return type(value) is str and bool(value) and value == value.strip()


def _is_lower_hex_head(value):
    return (type(value) is str and len(value) == 40
            and all(character in _HEX for character in value))


def _refusal(name, state):
    """Return fail-closed evidence carrying no unverified bindings."""
    if not _is_exact_name(name):
        name = ''
    return RequiredCheckEvidence(name=name, state=state)


def build_required_check_evidence(project, head, configured_check, result):
    """Build one required-check evidence record for a GitHub-mode check.

    ``configured_check`` is a ``merge_gate_decision.ConfiguredCheck`` whose mode
    is ``github`` and whose test selection is exactly its own check name.
    ``result`` is the ``github_check_result.CheckResult`` for that name, exact
    ``head`` and trusted app. PASS maps to ``passed``, FAIL to ``failed``,
    PENDING to ``pending`` and NOT_RUN to ``missing``, never ``passed``.

    A non-GitHub mode, a head that is not 40 lowercase hexadecimal characters,
    a malformed or refused check result, or a refused evidence binding returns
    fail-closed evidence with state ``unknown``. A test selection other than
    exactly the check name returns state ``mismatched`` and creates no outcome
    for any other name. This function never raises.
    """
    if type(configured_check) is not ConfiguredCheck:
        return _refusal('', CHECK_STATE_UNKNOWN)
    name = configured_check.name
    if not _is_exact_name(name):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    if (type(configured_check.mode) is not str
            or configured_check.mode != GITHUB_MODE):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    if not _is_lower_hex_head(head):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    tests = configured_check.tests
    if type(tests) not in (tuple, list):
        return _refusal(name, CHECK_STATE_MISMATCHED)
    if len(tests) != 1 or type(tests[0]) is not str or tests[0] != name:
        return _refusal(name, CHECK_STATE_MISMATCHED)

    if type(result) is not CheckResult:
        return _refusal(name, CHECK_STATE_UNKNOWN)
    if type(result.status) is not str:
        return _refusal(name, CHECK_STATE_UNKNOWN)
    mapped = _RESULT_MAP.get(result.status)
    if mapped is None:
        return _refusal(name, CHECK_STATE_UNKNOWN)

    state, binding_outcome = mapped
    evidence = {
        'project': project,
        'commit': head,
        'mode': GITHUB_MODE,
        'results': {name: binding_outcome},
    }
    expected = {
        'project': project,
        'commit': head,
        'mode': GITHUB_MODE,
        'selection': (name,),
    }
    accepted, _code = evidence_binding_status(evidence, expected=expected)
    if not accepted:
        return _refusal(name, CHECK_STATE_UNKNOWN)

    return RequiredCheckEvidence(
        name=name,
        state=state,
        project=project,
        head=head,
        recorded_mode=GITHUB_MODE,
        selected_tests=(name,),
        test_outcomes=(TestOutcome(name=name, outcome=state),),
    )
