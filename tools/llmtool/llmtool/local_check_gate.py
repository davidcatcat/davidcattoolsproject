"""#2793 A13.2: Local-mode check evidence for the merge gate. Pure.

Design: docs/design/a13-test-execution-modes.md, section "Evidence binding".
The local execution mode reports one configured check as one unit: the check
named by the configured check name. Its single outcome comes from a confirmed
``llmtool.local_check_runner.LocalCheckResult`` for that check. This module
maps that result to a ``merge_gate_decision.RequiredCheckEvidence`` and
requires ``llmtool.evidence_binding.evidence_binding_status`` to accept the
evidence mapping before returning it.

Refusals never raise and never include a caller value in a message. They return
the merge gate's existing fail-closed state words (``unknown`` for invalid
input or an evidence-binding refusal, ``mismatched`` for a test selection that
is not exactly the check name). The function keeps no output text beyond what
the result already holds and performs no file, Git, ``gh``, network or process
access.

``check_evidence_assembly`` calls it for each check run locally. It only builds
evidence; it decides no merge and opens nothing by itself.
"""

from .evidence_binding import evidence_binding_status
from .github_check_gate import (
    CHECK_STATE_FAILED,
    CHECK_STATE_MISMATCHED,
    CHECK_STATE_UNKNOWN,
)
from .local_check_runner import (
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
)
from .merge_gate_decision import (
    CHECK_STATE_PASSED,
    ConfiguredCheck,
    RequiredCheckEvidence,
    TestOutcome,
    _is_exact_nonempty_str,
    is_full_commit_head,
)

__all__ = [
    'CHECK_STATE_FAILED',
    'CHECK_STATE_MISMATCHED',
    'CHECK_STATE_UNKNOWN',
    'build_required_check_evidence',
]


def _refusal(name, state):
    """Return fail-closed evidence carrying no unverified bindings."""
    if not _is_exact_nonempty_str(name):
        name = ''
    return RequiredCheckEvidence(name=name, state=state)


def _map_local_result(result):
    """Map a validated LocalCheckResult to ``(gate_state, binding_outcome)``."""
    if type(result) is not LocalCheckResult:
        return None
    if (type(result.execution_mode) is not str
            or result.execution_mode != LOCAL_EXECUTION_MODE):
        return None
    if type(result.status) is not str:
        return None
    if result.status == STATUS_EXITED:
        if type(result.exit_code) is not int:
            return None
        if result.exit_code == 0:
            return CHECK_STATE_PASSED, 'PASS'
        return CHECK_STATE_FAILED, 'FAIL'
    if result.status == STATUS_TIMEOUT:
        return CHECK_STATE_FAILED, 'ERROR'
    return None


def build_required_check_evidence(project, head, configured_check, result):
    """Build one required-check evidence record for a local-mode check.

    ``configured_check`` is a ``merge_gate_decision.ConfiguredCheck`` whose mode
    is ``local`` and whose test selection is exactly its own check name.
    ``result`` is the confirmed ``local_check_runner.LocalCheckResult`` for
    that check. ``EXITED`` with exit code ``0`` maps to ``passed``, ``EXITED``
    with a non-zero exit code maps to ``failed``, and ``TIMEOUT`` maps to
    ``failed`` (recorded with a non-``PASS`` binding outcome). Nothing else is
    ever ``passed``.

    A non-local mode, a head that is not 40 lowercase hexadecimal characters,
    an invalid check name, a malformed or non-local result, an unknown status,
    or a refused evidence binding returns fail-closed evidence with state
    ``unknown``. A test selection other than exactly the check name returns
    state ``mismatched`` and creates no outcome for any other name. This
    function never raises.
    """
    if type(configured_check) is not ConfiguredCheck:
        return _refusal('', CHECK_STATE_UNKNOWN)
    name = configured_check.name
    if not _is_exact_nonempty_str(name):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    if (type(configured_check.mode) is not str
            or configured_check.mode != LOCAL_EXECUTION_MODE):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    if not is_full_commit_head(head):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    tests = configured_check.tests
    if type(tests) not in (tuple, list):
        return _refusal(name, CHECK_STATE_MISMATCHED)
    if len(tests) != 1 or type(tests[0]) is not str or tests[0] != name:
        return _refusal(name, CHECK_STATE_MISMATCHED)

    mapped = _map_local_result(result)
    if mapped is None:
        return _refusal(name, CHECK_STATE_UNKNOWN)

    state, binding_outcome = mapped
    evidence = {
        'project': project,
        'commit': head,
        'mode': result.execution_mode,
        'results': {name: binding_outcome},
    }
    expected = {
        'project': project,
        'commit': head,
        'mode': LOCAL_EXECUTION_MODE,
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
        recorded_mode=LOCAL_EXECUTION_MODE,
        selected_tests=(name,),
        test_outcomes=(TestOutcome(name=name, outcome=state),),
    )
