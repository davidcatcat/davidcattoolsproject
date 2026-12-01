"""#2793 A13.2: pure fail-closed merge-gate decision for llmtool-mediated merges."""
from dataclasses import dataclass
import re
from typing import Dict, Optional, Sequence, Set, Tuple

MERGE_KIND_AUTOMATIC = 'automatic'
MERGE_KIND_MANUAL = 'manual'
MERGE_KINDS = frozenset({MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL})

EXECUTION_MODES = frozenset({'local', 'github', 'remote'})

CHECK_STATE_PASSED = 'passed'
TEST_OUTCOME_PASSED = 'passed'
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
class TestOutcome:
    """Recorded outcome for a single configured test in a required check."""

    name: str
    outcome: str


@dataclass(frozen=True)
class ConfiguredCheck:
    """Explicitly configured required check with its mode and test selection."""

    name: str
    mode: str
    tests: Sequence[str]


@dataclass(frozen=True)
class RequiredCheckEvidence:
    """Evidence state and required bindings for one required check."""

    name: str
    state: str
    project: Optional[str] = None
    head: Optional[str] = None
    recorded_mode: Optional[str] = None
    selected_tests: Optional[Sequence[str]] = None
    test_outcomes: Optional[Sequence[TestOutcome]] = None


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
    authorized: bool = False


@dataclass(frozen=True)
class MergeGateDecision:
    """Pure merge-gate decision with fixed upper-case status code."""

    allowed: bool
    code: str


_COMMIT_HEAD_RE = re.compile(r'[0-9a-f]{40}')


def is_full_commit_head(value: object) -> bool:
    """True iff ``value`` is exactly a 40-character lowercase hex commit ID."""
    return type(value) is str and _COMMIT_HEAD_RE.fullmatch(value) is not None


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


def _check_test_selection_and_outcomes(
    configured_tests: Set[str],
    selected_tests: object,
    test_outcomes: object,
) -> Optional[str]:
    if selected_tests is None:
        return 'REQUIRED_CHECK_MISSING'
    if not isinstance(selected_tests, (tuple, list)):
        return 'REQUIRED_CHECK_UNKNOWN'
    if not selected_tests:
        return 'REQUIRED_CHECK_MISSING'

    selected_set: set = set()
    for test_name in selected_tests:
        if not _is_exact_nonempty_str(test_name):
            return 'REQUIRED_CHECK_UNKNOWN'
        if test_name in selected_set:
            return 'REQUIRED_CHECK_MISMATCHED'
        selected_set.add(test_name)

    if selected_set != configured_tests:
        return 'REQUIRED_CHECK_MISMATCHED'

    if test_outcomes is None:
        return 'REQUIRED_CHECK_MISSING'
    if not isinstance(test_outcomes, (tuple, list)):
        return 'REQUIRED_CHECK_UNKNOWN'
    if not test_outcomes:
        return 'REQUIRED_CHECK_MISSING'

    outcome_names: set = set()
    for entry in test_outcomes:
        if not isinstance(entry, TestOutcome):
            return 'REQUIRED_CHECK_UNKNOWN'
        if not _is_exact_nonempty_str(entry.name):
            return 'REQUIRED_CHECK_UNKNOWN'
        if entry.name in outcome_names:
            return 'REQUIRED_CHECK_MISMATCHED'
        outcome_names.add(entry.name)
        if type(entry.outcome) is not str:
            return 'REQUIRED_CHECK_UNKNOWN'
        if entry.outcome != TEST_OUTCOME_PASSED:
            if entry.outcome in _BLOCKING_CHECK_CODES:
                return _BLOCKING_CHECK_CODES[entry.outcome]
            if entry.outcome in ('error', 'skipped'):
                return 'REQUIRED_CHECK_FAILED'
            return 'REQUIRED_CHECK_UNKNOWN'

    if outcome_names != configured_tests:
        return 'REQUIRED_CHECK_MISMATCHED'

    return None


def _check_single_required_check(
    item: object,
    seen_names: set,
    configured_map: Dict[str, Tuple[str, Set[str]]],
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

    configured = configured_map.get(item.name)
    if configured is None:
        return 'REQUIRED_CHECK_MISMATCHED'
    configured_mode, configured_tests = configured

    if type(item.state) is not str:
        return 'REQUIRED_CHECK_UNKNOWN'
    if item.state != CHECK_STATE_PASSED:
        return _BLOCKING_CHECK_CODES.get(item.state, 'REQUIRED_CHECK_UNKNOWN')

    if item.project is None:
        return 'REQUIRED_CHECK_MISSING'
    if (
        not _is_exact_nonempty_str(item.project)
        or item.project != target_project
    ):
        return 'REQUIRED_CHECK_MISMATCHED'

    if item.head is None:
        return 'REQUIRED_CHECK_MISSING'
    if not _is_exact_nonempty_str(item.head) or item.head != target_head:
        return 'REQUIRED_CHECK_MISMATCHED'

    if item.recorded_mode is None:
        return 'REQUIRED_CHECK_MISSING'
    if (
        type(item.recorded_mode) is not str
        or item.recorded_mode not in EXECUTION_MODES
    ):
        return 'REQUIRED_CHECK_UNKNOWN'
    if item.recorded_mode != configured_mode:
        return 'REQUIRED_CHECK_MISMATCHED'

    return _check_test_selection_and_outcomes(
        configured_tests, item.selected_tests, item.test_outcomes
    )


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


def _validate_configured_checks(
    configured_checks: object,
) -> Tuple[Optional[Dict[str, Tuple[str, Set[str]]]], Optional[str]]:
    if not isinstance(configured_checks, (tuple, list)):
        return None, 'CONFIGURED_CHECKS_INVALID'
    configured_map: Dict[str, Tuple[str, Set[str]]] = {}
    for entry in configured_checks:
        if not isinstance(entry, ConfiguredCheck):
            return None, 'CONFIGURED_CHECKS_INVALID'
        if not _is_exact_nonempty_str(entry.name):
            return None, 'CONFIGURED_CHECKS_INVALID'
        if entry.name in configured_map:
            return None, 'CONFIGURED_CHECKS_INVALID'
        if type(entry.mode) is not str or entry.mode not in EXECUTION_MODES:
            return None, 'CONFIGURED_CHECKS_INVALID'
        if not isinstance(entry.tests, (tuple, list)) or not entry.tests:
            return None, 'CONFIGURED_CHECKS_INVALID'
        test_set: Set[str] = set()
        for test_name in entry.tests:
            if not _is_exact_nonempty_str(test_name):
                return None, 'CONFIGURED_CHECKS_INVALID'
            if test_name in test_set:
                return None, 'CONFIGURED_CHECKS_INVALID'
            test_set.add(test_name)
        configured_map[entry.name] = (entry.mode, test_set)
    return configured_map, None


def decide_merge_gate(
    *,
    merge_kind: str,
    project: str,
    head: str,
    formal_pass: Optional[FormalPass],
    configured_checks: Sequence[ConfiguredCheck],
    required_checks: Sequence[RequiredCheckEvidence],
    not_tested: NotTestedStatus,
    human_acceptance: Optional[HumanAcceptance] = None,
) -> MergeGateDecision:
    """Evaluate llmtool merge-gate rules fail-closed from explicit inputs."""
    if type(merge_kind) is not str or merge_kind not in MERGE_KINDS:
        return _refuse('MERGE_KIND_INVALID')
    if not _is_exact_nonempty_str(project):
        return _refuse('TARGET_PROJECT_INVALID')
    if not is_full_commit_head(head):
        return _refuse('TARGET_HEAD_INVALID')

    pass_error = _check_formal_pass(formal_pass, head)
    if pass_error is not None:
        return _refuse(pass_error)

    configured_map, configured_error = _validate_configured_checks(
        configured_checks
    )
    if configured_error is not None or configured_map is None:
        return _refuse(configured_error or 'CONFIGURED_CHECKS_INVALID')

    if not isinstance(required_checks, (tuple, list)):
        return _refuse('REQUIRED_CHECKS_INVALID')

    seen_names: set = set()
    for check in required_checks:
        check_error = _check_single_required_check(
            check, seen_names, configured_map, project, head
        )
        if check_error is not None:
            return _refuse(check_error)

    if set(configured_map) - seen_names:
        return _refuse('REQUIRED_CHECK_MISSING')

    if (
        not isinstance(not_tested, NotTestedStatus)
        or type(not_tested.active) is not bool
    ):
        return _refuse('NOT_TESTED_STATUS_INVALID')

    if not not_tested.active:
        if not configured_map:
            return _refuse('REQUIRED_CHECK_MISSING')
        return MergeGateDecision(allowed=True, code=MERGE_ALLOWED)

    if merge_kind == MERGE_KIND_AUTOMATIC:
        return _refuse('NOT_TESTED_AUTO_MERGE_FORBIDDEN')

    if configured_map or required_checks:
        return _refuse('NOT_TESTED_WITH_REQUIRED_CHECKS')

    if not _is_exact_nonempty_str(not_tested.scope):
        return _refuse('NOT_TESTED_SCOPE_MISSING')
    if not _is_exact_nonempty_str(not_tested.reason):
        return _refuse('NOT_TESTED_REASON_MISSING')

    acceptance_error = _check_human_acceptance(
        human_acceptance, project, head
    )
    if acceptance_error is not None:
        return _refuse(acceptance_error)

    return MergeGateDecision(allowed=True, code=MERGE_ALLOWED)
