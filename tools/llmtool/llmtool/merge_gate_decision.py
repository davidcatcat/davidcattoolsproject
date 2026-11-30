"""#2793 A13.2: pure fail-closed merge-gate decision for llmtool-mediated merges."""
from dataclasses import dataclass
from typing import Optional, Sequence

MERGE_KIND_AUTOMATIC = 'automatic'
MERGE_KIND_MANUAL = 'manual'
MERGE_KINDS = frozenset({MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL})

EXECUTION_MODES = frozenset({'local', 'github', 'remote'})

CHECK_STATE_PASSED = 'passed'
_BLOCKING_CHECK_CODES = {
    'failed': 'REQUIRED_CHECK_FAILED',
    'pending': 'REQUIRED_CHECK_PENDING',
    'unavailable': 'REQUIRED_CHECK_UNAVAILABLE',
    'stale': 'REQUIRED_CHECK_STALE',
    'mismatched': 'REQUIRED_CHECK_MISMATCHED',
    'missing': 'REQUIRED_CHECK_MISSING',
    'unknown': 'REQUIRED_CHECK_UNKNOWN',
}

MERGE_ALLOWED = 'MERGE_ALLOWED'


@dataclass(frozen=True)
class FormalPass:
    """Independent formal review PASS bound to an exact commit head."""

    passed: bool
    head: str


@dataclass(frozen=True)
class RequiredCheckEvidence:
    """Evidence state (and optional bindings) for one required check."""

    name: str
    state: str
    project: Optional[str] = None
    head: Optional[str] = None
    expected_mode: Optional[str] = None
    recorded_mode: Optional[str] = None


@dataclass(frozen=True)
class NotTestedStatus:
    """Explicit NO-TEST status for projects configured with zero checks."""

    active: bool
    scope: Optional[str] = None
    reason: Optional[str] = None


@dataclass(frozen=True)
class HumanAcceptance:
    """Separately recorded authorized human acceptance for project and head."""

    accepted: bool
    project: str
    head: str
    authorized: bool = True


@dataclass(frozen=True)
class MergeGateDecision:
    """Pure merge-gate decision with fixed upper-case status code."""

    allowed: bool
    code: str


def _is_exact_nonempty_str(value: object) -> bool:
    return type(value) is str and bool(value) and value == value.strip()


def _refuse(code: str) -> MergeGateDecision:
    return MergeGateDecision(allowed=False, code=code)


def _check_formal_pass(
    formal_pass: object,
    target_head: str,
) -> Optional[str]:
    if formal_pass is None:
        return 'FORMAL_PASS_MISSING'
    if not isinstance(formal_pass, FormalPass):
        return 'FORMAL_PASS_INVALID'
    if type(formal_pass.passed) is not bool or not formal_pass.passed:
        return 'FORMAL_PASS_NOT_PASSED'
    if (
        not _is_exact_nonempty_str(formal_pass.head)
        or formal_pass.head != target_head
    ):
        return 'FORMAL_PASS_HEAD_MISMATCH'
    return None


def _check_single_required_check(
    item: object,
    seen_names: set,
    target_project: str,
    target_head: str,
) -> Optional[str]:
    if not isinstance(item, RequiredCheckEvidence):
        return 'REQUIRED_CHECK_UNKNOWN'
    if not _is_exact_nonempty_str(item.name):
        return 'REQUIRED_CHECK_UNKNOWN'
    if item.name in seen_names:
        return 'REQUIRED_CHECKS_INVALID'
    seen_names.add(item.name)

    if type(item.state) is not str:
        return 'REQUIRED_CHECK_UNKNOWN'
    if item.state != CHECK_STATE_PASSED:
        return _BLOCKING_CHECK_CODES.get(item.state, 'REQUIRED_CHECK_UNKNOWN')

    if item.project is not None and (
        not _is_exact_nonempty_str(item.project)
        or item.project != target_project
    ):
        return 'REQUIRED_CHECK_MISMATCHED'
    if item.head is not None and (
        not _is_exact_nonempty_str(item.head)
        or item.head != target_head
    ):
        return 'REQUIRED_CHECK_MISMATCHED'

    if item.expected_mode is not None:
        if (
            type(item.expected_mode) is not str
            or item.expected_mode not in EXECUTION_MODES
        ):
            return 'REQUIRED_CHECK_UNKNOWN'
        if (
            type(item.recorded_mode) is not str
            or item.recorded_mode != item.expected_mode
        ):
            return 'REQUIRED_CHECK_MISMATCHED'
    elif item.recorded_mode is not None and (
        type(item.recorded_mode) is not str
        or item.recorded_mode not in EXECUTION_MODES
    ):
        return 'REQUIRED_CHECK_UNKNOWN'

    return None


def _check_human_acceptance(
    human_acceptance: object,
    target_project: str,
    target_head: str,
) -> Optional[str]:
    if human_acceptance is None:
        return 'HUMAN_ACCEPTANCE_MISSING'
    if not isinstance(human_acceptance, HumanAcceptance):
        return 'HUMAN_ACCEPTANCE_INVALID'
    if (
        type(human_acceptance.accepted) is not bool
        or not human_acceptance.accepted
    ):
        return 'HUMAN_ACCEPTANCE_NOT_ACCEPTED'
    if (
        type(human_acceptance.authorized) is not bool
        or not human_acceptance.authorized
    ):
        return 'HUMAN_ACCEPTANCE_UNAUTHORIZED'
    if (
        not _is_exact_nonempty_str(human_acceptance.project)
        or human_acceptance.project != target_project
    ):
        return 'HUMAN_ACCEPTANCE_PROJECT_MISMATCH'
    if (
        not _is_exact_nonempty_str(human_acceptance.head)
        or human_acceptance.head != target_head
    ):
        return 'HUMAN_ACCEPTANCE_HEAD_MISMATCH'
    return None


def decide_merge_gate(
    *,
    merge_kind: str,
    project: str,
    head: str,
    formal_pass: Optional[FormalPass],
    required_checks: Sequence[RequiredCheckEvidence],
    not_tested: NotTestedStatus,
    human_acceptance: Optional[HumanAcceptance] = None,
) -> MergeGateDecision:
    """Evaluate llmtool merge-gate rules fail-closed from explicit inputs."""
    if type(merge_kind) is not str or merge_kind not in MERGE_KINDS:
        return _refuse('MERGE_KIND_INVALID')
    if not _is_exact_nonempty_str(project):
        return _refuse('TARGET_PROJECT_INVALID')
    if not _is_exact_nonempty_str(head):
        return _refuse('TARGET_HEAD_INVALID')

    pass_error = _check_formal_pass(formal_pass, head)
    if pass_error is not None:
        return _refuse(pass_error)

    if not isinstance(required_checks, (tuple, list)):
        return _refuse('REQUIRED_CHECKS_INVALID')

    seen_names: set = set()
    for check in required_checks:
        check_error = _check_single_required_check(
            check, seen_names, project, head
        )
        if check_error is not None:
            return _refuse(check_error)

    if (
        not isinstance(not_tested, NotTestedStatus)
        or type(not_tested.active) is not bool
    ):
        return _refuse('NOT_TESTED_STATUS_INVALID')

    if not not_tested.active:
        if not required_checks:
            return _refuse('REQUIRED_CHECK_MISSING')
        return MergeGateDecision(allowed=True, code=MERGE_ALLOWED)

    if merge_kind == MERGE_KIND_AUTOMATIC:
        return _refuse('NOT_TESTED_AUTO_MERGE_FORBIDDEN')

    acceptance_error = _check_human_acceptance(
        human_acceptance, project, head
    )
    if acceptance_error is not None:
        return _refuse(acceptance_error)

    return MergeGateDecision(allowed=True, code=MERGE_ALLOWED)
