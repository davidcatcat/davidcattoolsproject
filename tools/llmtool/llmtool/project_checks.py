"""Project trust checks list validation.

Issue #2793 (A13): a project trust document declares a ``checks`` list.
An empty list is valid and reports ``NOT_TESTED``.  Every configured entry is
required, has a unique non-empty name, an explicit execution mode parsed by
``llmtool.execution_mode.parse_execution_mode``, and exactly one mode-appropriate
target: ``command`` (a non-empty list of non-empty strings) for ``local`` and
``remote`` modes, or ``github_check`` (a non-empty string covered by a trusted
workflow in ``ci_trust``) for ``github`` mode.

This is a pure module: it performs no file, Git, ``gh``, or network access.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .execution_mode import (
    EXECUTION_MODE_INVALID,
    EXECUTION_MODE_MISSING,
    EXECUTION_MODE_MULTIPLE,
    ExecutionModeError,
    parse_execution_mode,
)

__all__ = [
    'CONFIGURED',
    'NOT_TESTED',
    'PROJECT_CHECKS_INVALID',
    'PROJECT_CHECK_COMMAND_INVALID',
    'PROJECT_CHECK_CONFLICTING_TARGET',
    'PROJECT_CHECK_FIELD_MODE_MISMATCH',
    'PROJECT_CHECK_GITHUB_CHECK_INVALID',
    'PROJECT_CHECK_GITHUB_UNTRUSTED',
    'PROJECT_CHECK_INVALID',
    'PROJECT_CHECK_NAME_DUPLICATE',
    'PROJECT_CHECK_NAME_INVALID',
    'PROJECT_CHECK_NAME_MISSING',
    'PROJECT_CHECK_REQUIRED_ONLY',
    'PROJECT_CHECK_TARGET_MISSING',
    'ProjectCheck',
    'ProjectChecksError',
    'ProjectChecksResult',
    'validate_project_checks',
]

NOT_TESTED = 'NOT_TESTED'
CONFIGURED = 'CONFIGURED'

PROJECT_CHECKS_INVALID = 'PROJECT_CHECKS_INVALID'
PROJECT_CHECK_INVALID = 'PROJECT_CHECK_INVALID'
PROJECT_CHECK_NAME_MISSING = 'PROJECT_CHECK_NAME_MISSING'
PROJECT_CHECK_NAME_INVALID = 'PROJECT_CHECK_NAME_INVALID'
PROJECT_CHECK_NAME_DUPLICATE = 'PROJECT_CHECK_NAME_DUPLICATE'
PROJECT_CHECK_REQUIRED_ONLY = 'PROJECT_CHECK_REQUIRED_ONLY'
PROJECT_CHECK_TARGET_MISSING = 'PROJECT_CHECK_TARGET_MISSING'
PROJECT_CHECK_CONFLICTING_TARGET = 'PROJECT_CHECK_CONFLICTING_TARGET'
PROJECT_CHECK_FIELD_MODE_MISMATCH = 'PROJECT_CHECK_FIELD_MODE_MISMATCH'
PROJECT_CHECK_COMMAND_INVALID = 'PROJECT_CHECK_COMMAND_INVALID'
PROJECT_CHECK_GITHUB_CHECK_INVALID = 'PROJECT_CHECK_GITHUB_CHECK_INVALID'
PROJECT_CHECK_GITHUB_UNTRUSTED = 'PROJECT_CHECK_GITHUB_UNTRUSTED'

_REFUSAL_CODES = frozenset((
    PROJECT_CHECKS_INVALID,
    PROJECT_CHECK_INVALID,
    PROJECT_CHECK_NAME_MISSING,
    PROJECT_CHECK_NAME_INVALID,
    PROJECT_CHECK_NAME_DUPLICATE,
    PROJECT_CHECK_REQUIRED_ONLY,
    PROJECT_CHECK_TARGET_MISSING,
    PROJECT_CHECK_CONFLICTING_TARGET,
    PROJECT_CHECK_FIELD_MODE_MISMATCH,
    PROJECT_CHECK_COMMAND_INVALID,
    PROJECT_CHECK_GITHUB_CHECK_INVALID,
    PROJECT_CHECK_GITHUB_UNTRUSTED,
    EXECUTION_MODE_MISSING,
    EXECUTION_MODE_MULTIPLE,
    EXECUTION_MODE_INVALID,
))

_ALLOWED_ENTRY_KEYS = frozenset(('name', 'mode', 'command', 'github_check', 'required'))


class ProjectChecksError(ValueError):
    """Refusal raised when a project ``checks`` list is malformed or untrusted.

    Carries a fixed upper-case refusal code and never includes any offending
    caller value in the exception message or attributes.
    """

    def __init__(self, code):
        if type(code) is not str or code not in _REFUSAL_CODES:
            code = PROJECT_CHECK_INVALID
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ProjectCheck:
    """Validated project check configuration."""

    name: str
    mode: str
    command: tuple[str, ...] | None = None
    github_check: str | None = None
    required: bool = True


@dataclass(frozen=True)
class ProjectChecksResult:
    """Result of validating a project ``checks`` list."""

    status: str
    checks: tuple[ProjectCheck, ...]


def _is_nonempty_text(value):
    return (
        type(value) is str
        and bool(value)
        and not value.isspace()
        and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    )


def _covered_github_checks(ci_trust):
    if not isinstance(ci_trust, Mapping):
        return frozenset()
    workflows = ci_trust.get('workflows')
    if type(workflows) not in (list, tuple):
        return frozenset()
    covered = set()
    for workflow in workflows:
        if not isinstance(workflow, Mapping):
            continue
        for field in ('code_check', 'docs_check'):
            check_name = workflow.get(field)
            if _is_nonempty_text(check_name):
                covered.add(check_name)
    return frozenset(covered)


def _validate_name(entry, seen_names):
    if 'name' not in entry or entry['name'] is None:
        raise ProjectChecksError(PROJECT_CHECK_NAME_MISSING)
    name = entry['name']
    if type(name) is not str:
        raise ProjectChecksError(PROJECT_CHECK_NAME_INVALID)
    if not name or name.isspace():
        raise ProjectChecksError(PROJECT_CHECK_NAME_MISSING)
    if not _is_nonempty_text(name):
        raise ProjectChecksError(PROJECT_CHECK_NAME_INVALID)
    if name in seen_names:
        raise ProjectChecksError(PROJECT_CHECK_NAME_DUPLICATE)
    seen_names.add(name)
    return name


def _validate_command(entry):
    command = entry['command']
    if type(command) not in (list, tuple) or not command:
        raise ProjectChecksError(PROJECT_CHECK_COMMAND_INVALID)
    for part in command:
        if not _is_nonempty_text(part):
            raise ProjectChecksError(PROJECT_CHECK_COMMAND_INVALID)
    return tuple(command)


def _validate_github_check(entry, covered_checks):
    github_check = entry['github_check']
    if not _is_nonempty_text(github_check):
        raise ProjectChecksError(PROJECT_CHECK_GITHUB_CHECK_INVALID)
    if github_check not in covered_checks:
        raise ProjectChecksError(PROJECT_CHECK_GITHUB_UNTRUSTED)
    return github_check


def validate_project_checks(checks, ci_trust=None):
    """Validate a project trust document's ``checks`` list.

    An empty list is valid and returns ``ProjectChecksResult(status=NOT_TESTED,
    checks=())``.  Each non-empty entry is required and must declare a unique
    non-empty ``name``, a valid ``mode`` parsed by ``parse_execution_mode``,
    and exactly one of ``command`` (for ``local``/``remote``) or
    ``github_check`` (for ``github``, covered by ``ci_trust``).
    """
    if type(checks) not in (list, tuple):
        raise ProjectChecksError(PROJECT_CHECKS_INVALID)

    if not checks:
        return ProjectChecksResult(status=NOT_TESTED, checks=())

    seen_names = set()
    covered_checks = None
    validated = []

    for entry in checks:
        if not isinstance(entry, Mapping):
            raise ProjectChecksError(PROJECT_CHECK_INVALID)
        if not set(entry.keys()) <= _ALLOWED_ENTRY_KEYS:
            raise ProjectChecksError(PROJECT_CHECK_INVALID)
        if 'required' in entry and entry['required'] is not True:
            raise ProjectChecksError(PROJECT_CHECK_REQUIRED_ONLY)

        name = _validate_name(entry, seen_names)
        try:
            mode = parse_execution_mode(entry.get('mode'))
        except ExecutionModeError as exc:
            raise ProjectChecksError(exc.code) from None

        has_command = 'command' in entry
        has_github = 'github_check' in entry
        if has_command and has_github:
            raise ProjectChecksError(PROJECT_CHECK_CONFLICTING_TARGET)
        if not has_command and not has_github:
            raise ProjectChecksError(PROJECT_CHECK_TARGET_MISSING)

        if mode in ('local', 'remote'):
            if has_github:
                raise ProjectChecksError(PROJECT_CHECK_FIELD_MODE_MISMATCH)
            command = _validate_command(entry)
            validated.append(
                ProjectCheck(name=name, mode=mode, command=command, required=True)
            )
        else:
            if has_command:
                raise ProjectChecksError(PROJECT_CHECK_FIELD_MODE_MISMATCH)
            if covered_checks is None:
                covered_checks = _covered_github_checks(ci_trust)
            github_check = _validate_github_check(entry, covered_checks)
            validated.append(
                ProjectCheck(
                    name=name,
                    mode=mode,
                    github_check=github_check,
                    required=True,
                )
            )

    return ProjectChecksResult(status=CONFIGURED, checks=tuple(validated))
