"""#3560 A13.2: run a project's local checks and store each result.

The entry takes a project key, the project's validated checks, the absolute
top-level path of the repository and the exact commit to test.  For every
check configured in ``local`` mode, in the configured order, it runs the
check command on a clean export of that commit through
``selfdev_local_check.run_selfdev_local_check`` and saves the outcome under
the project, head and check name in ``local_check_result_store``.

A failing or timed-out check is a result and is saved like a passing one.
A refusal from the local run saves nothing for that check, stops the run and
is reported with the run's own fixed code.  Checks in other execution modes
are neither run nor reported.

The entry returns only the check name and the saved outcome or refusal code.
It never returns or raises output text, a path, a command or any other caller
value.  The run and save functions are replaceable for tests; the real ones
are the defaults.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .local_check_result_store import save_local_check_result
from .local_check_runner import (
    MAX_OUTPUT_BYTES,
    MAX_TIMEOUT_SECONDS,
    LocalCheckResult,
)
from .merge_gate_decision import is_full_commit_head
from .project_checks import ProjectCheck
from .project_key import ProjectKeyError, check_key
from .selfdev_local_check import (
    SelfdevLocalCheckError,
    run_selfdev_local_check,
)

__all__ = [
    'PROJECT_LOCAL_CHECKS_CHECKS_INVALID',
    'PROJECT_LOCAL_CHECKS_HEAD_INVALID',
    'PROJECT_LOCAL_CHECKS_INPUT_INVALID',
    'PROJECT_LOCAL_CHECKS_INVALID',
    'PROJECT_LOCAL_CHECKS_PROJECT_INVALID',
    'PROJECT_LOCAL_CHECKS_RUN_FAILED',
    'PROJECT_LOCAL_CHECKS_SAVE_FAILED',
    'ProjectLocalCheckOutcome',
    'ProjectLocalCheckRun',
    'ProjectLocalCheckRunResult',
    'ProjectLocalChecksError',
    'ProjectLocalChecksRunError',
    'run_project_local_checks',
]

PROJECT_LOCAL_CHECKS_INVALID = 'PROJECT_LOCAL_CHECKS_INVALID'
# The project, the head and the checks are all caller inputs; each refusal is
# reported under the same fixed code as the acceptance item names one code.
PROJECT_LOCAL_CHECKS_INPUT_INVALID = PROJECT_LOCAL_CHECKS_INVALID
PROJECT_LOCAL_CHECKS_PROJECT_INVALID = PROJECT_LOCAL_CHECKS_INVALID
PROJECT_LOCAL_CHECKS_HEAD_INVALID = PROJECT_LOCAL_CHECKS_INVALID
PROJECT_LOCAL_CHECKS_CHECKS_INVALID = PROJECT_LOCAL_CHECKS_INVALID
PROJECT_LOCAL_CHECKS_RUN_FAILED = 'PROJECT_LOCAL_CHECKS_RUN_FAILED'
PROJECT_LOCAL_CHECKS_SAVE_FAILED = 'PROJECT_LOCAL_CHECKS_SAVE_FAILED'

_REFUSAL_CODES = frozenset((
    PROJECT_LOCAL_CHECKS_INVALID,
    PROJECT_LOCAL_CHECKS_RUN_FAILED,
    PROJECT_LOCAL_CHECKS_SAVE_FAILED,
))

_EXECUTION_MODES = frozenset(('local', 'remote', 'github'))
_LOCAL_MODE = 'local'


class ProjectLocalChecksError(ValueError):
    """A refusal with one fixed code; it never carries a caller value."""

    def __init__(self, code):
        if type(code) is not str or code not in _REFUSAL_CODES:
            code = PROJECT_LOCAL_CHECKS_INVALID
        self.code = code
        super().__init__(code)


ProjectLocalChecksRunError = ProjectLocalChecksError


@dataclass(frozen=True)
class ProjectLocalCheckRun:
    """One local check's saved outcome or the refusal code that stopped it."""

    name: str
    result: Optional[LocalCheckResult] = None
    refusal_code: Optional[str] = None

    @property
    def code(self):
        return self.refusal_code

    @property
    def refusal(self):
        return self.refusal_code

    @property
    def outcome(self):
        return self.result


ProjectLocalCheckOutcome = ProjectLocalCheckRun
ProjectLocalCheckRunResult = ProjectLocalCheckRun


def _is_text(value):
    return (
        type(value) is str
        and bool(value)
        and not value.isspace()
        and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    )


def _is_command(value):
    return (
        type(value) is tuple
        and bool(value)
        and all(_is_text(part) for part in value)
    )


def _is_valid_check(check):
    if type(check) is not ProjectCheck:
        return False
    if not _is_text(check.name):
        return False
    if type(check.mode) is not str or check.mode not in _EXECUTION_MODES:
        return False
    if check.required is not True:
        return False
    if check.mode in ('local', 'remote'):
        return _is_command(check.command) and check.github_check is None
    return _is_text(check.github_check) and check.command is None


def _validated_checks(checks):
    if type(checks) not in (list, tuple):
        raise ProjectLocalChecksError(PROJECT_LOCAL_CHECKS_INVALID)
    if not all(_is_valid_check(check) for check in checks):
        raise ProjectLocalChecksError(PROJECT_LOCAL_CHECKS_INVALID)
    names = [check.name for check in checks]
    if len(set(names)) != len(names):
        raise ProjectLocalChecksError(PROJECT_LOCAL_CHECKS_INVALID)
    return tuple(checks)


def _checked_inputs(project, checks, head, run, save):
    project_invalid = False
    try:
        check_key(project)
    except ProjectKeyError:
        project_invalid = True
    if project_invalid:
        # Raised outside the handler so the original exception is not
        # attached as this error's cause or context.
        raise ProjectLocalChecksError(PROJECT_LOCAL_CHECKS_INVALID) from None
    if not is_full_commit_head(head):
        raise ProjectLocalChecksError(PROJECT_LOCAL_CHECKS_INVALID)
    validated = _validated_checks(checks)
    if not callable(run) or not callable(save):
        raise ProjectLocalChecksError(PROJECT_LOCAL_CHECKS_INVALID)
    return validated


def run_project_local_checks(
    project,
    checks,
    repository,
    head,
    *,
    run=run_selfdev_local_check,
    save=save_local_check_result,
):
    """Run and save each configured local check; see the module text.

    ``project`` is a strict project key, ``checks`` the tuple returned by
    ``project_checks.validate_project_checks``, ``repository`` the absolute
    top-level path of a work tree and ``head`` a full commit id.  ``run`` and
    ``save`` replace the real local run and result store for tests.

    Returns a tuple with one ``ProjectLocalCheckRun`` per local check that was
    run, in the configured order, up to and including a refusing check.
    """
    local_checks = _checked_inputs(project, checks, head, run, save)

    outcomes = []
    for check in local_checks:
        if check.mode != _LOCAL_MODE:
            continue
        run_failed = False
        try:
            run_result = run(
                repository,
                head,
                list(check.command),
                timeout_seconds=MAX_TIMEOUT_SECONDS,
                max_output_bytes=MAX_OUTPUT_BYTES,
            )
        except SelfdevLocalCheckError as refusal:
            outcomes.append(
                ProjectLocalCheckRun(
                    name=check.name, refusal_code=refusal.code
                )
            )
            break
        except Exception:
            run_failed = True
            run_result = None
        if run_failed:
            # Raised outside the handler so the original exception is not
            # attached as this error's cause or context.
            raise ProjectLocalChecksError(
                PROJECT_LOCAL_CHECKS_RUN_FAILED
            ) from None
        try:
            outcome = run_result.outcome
        except Exception:
            run_failed = True
            outcome = None
        if run_failed:
            # Raised outside the handler so the original exception is not
            # attached as this error's cause or context.
            raise ProjectLocalChecksError(
                PROJECT_LOCAL_CHECKS_RUN_FAILED
            ) from None
        if type(outcome) is not LocalCheckResult:
            raise ProjectLocalChecksError(PROJECT_LOCAL_CHECKS_RUN_FAILED)
        try:
            save(project, head, check.name, outcome)
        except Exception:
            save_failed = True
        else:
            save_failed = False
        if save_failed:
            # Raised outside the handler so the original exception is not
            # attached as this error's cause or context.
            raise ProjectLocalChecksError(
                PROJECT_LOCAL_CHECKS_SAVE_FAILED
            ) from None
        outcomes.append(ProjectLocalCheckRun(name=check.name, result=outcome))
    return tuple(outcomes)
