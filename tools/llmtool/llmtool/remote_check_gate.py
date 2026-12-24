"""#2793 A13.2: Remote-mode check evidence for the merge gate. Pure.

Design: docs/design/a13-2-remote-mode-options.md, section 5. One declared
remote check is one entry, passed or failed by the exit code of its command.
Its confirmed result is a ``llmtool.local_check_runner.LocalCheckResult`` whose
``execution_mode`` is ``remote``. This module maps that result to a
``merge_gate_decision.RequiredCheckEvidence`` and requires
``llmtool.evidence_binding.evidence_binding_status`` to accept the evidence
with the mode ``remote`` before returning it. A result of another mode never
stands for a remote check; ``local_check_gate`` refuses a remote result in turn.

Refusals never raise and never include a caller value in a message. They return
the merge gate's existing fail-closed state words (``unknown`` for invalid
input or an evidence-binding refusal, ``mismatched`` for a test selection that
is not exactly the check name). No file, Git, ``gh``, network or process access.

``check_evidence_assembly`` calls it for each check run on the user's own host.
The checks themselves are run by ``project_remote_checks``, which
``task_advance`` calls in the merge step. This module only builds evidence; it
runs no check, decides no merge and opens nothing by itself.
"""

from .evidence_binding import evidence_binding_status
from .github_check_gate import (
    CHECK_STATE_FAILED,
    CHECK_STATE_MISMATCHED,
    CHECK_STATE_UNKNOWN,
)
from .local_check_runner import (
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
    'REMOTE_EXECUTION_MODE',
    'build_required_check_evidence',
]

REMOTE_EXECUTION_MODE = 'remote'


def _refusal(name, state):
    """Return fail-closed evidence carrying no unverified bindings."""
    if not _is_exact_nonempty_str(name):
        name = ''
    return RequiredCheckEvidence(name=name, state=state)


def _map_remote_result(result):
    """Map a validated remote result to ``(gate_state, binding_outcome)``."""
    if type(result) is not LocalCheckResult:
        return None
    if (type(result.execution_mode) is not str
            or result.execution_mode != REMOTE_EXECUTION_MODE):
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
    """Build one required-check evidence record for a remote-mode check.

    ``configured_check`` is a ``merge_gate_decision.ConfiguredCheck`` whose mode
    is ``remote`` and whose test selection is exactly its own check name.
    ``result`` is the confirmed ``LocalCheckResult`` with the mode ``remote``
    for that check. ``EXITED`` with exit code ``0`` maps to ``passed``,
    ``EXITED`` with a non-zero exit code and ``TIMEOUT`` map to ``failed``.
    Nothing else is ever ``passed``.

    A non-remote mode of the check or of the result, a head that is not 40
    lowercase hexadecimal characters, an invalid check name, a malformed
    result, an unknown status, or a refused evidence binding returns
    fail-closed evidence with state ``unknown``. A test selection other than
    exactly the check name returns state ``mismatched``. This function never
    raises.
    """
    if type(configured_check) is not ConfiguredCheck:
        return _refusal('', CHECK_STATE_UNKNOWN)
    name = configured_check.name
    if not _is_exact_nonempty_str(name):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    if (type(configured_check.mode) is not str
            or configured_check.mode != REMOTE_EXECUTION_MODE):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    if not is_full_commit_head(head):
        return _refusal(name, CHECK_STATE_UNKNOWN)

    tests = configured_check.tests
    if type(tests) not in (tuple, list):
        return _refusal(name, CHECK_STATE_MISMATCHED)
    if len(tests) != 1 or type(tests[0]) is not str or tests[0] != name:
        return _refusal(name, CHECK_STATE_MISMATCHED)

    mapped = _map_remote_result(result)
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
        'mode': REMOTE_EXECUTION_MODE,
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
        recorded_mode=REMOTE_EXECUTION_MODE,
        selected_tests=(name,),
        test_outcomes=(TestOutcome(name=name, outcome=state),),
    )
