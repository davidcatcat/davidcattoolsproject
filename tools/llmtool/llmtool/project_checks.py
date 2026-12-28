"""Project trust checks list validation.

Issue #2793 (A13): a project trust document declares a ``checks`` list.
An empty list is valid and reports ``NOT_TESTED``.  Every configured entry is
required, has a unique non-empty name, an explicit execution mode parsed by
``llmtool.execution_mode.parse_execution_mode``, and exactly one mode-appropriate
target: ``command`` (a non-empty list of non-empty strings) for ``local`` and
``remote`` modes, or ``github_check`` (a non-empty string covered by a trusted
workflow in ``ci_trust``) for ``github`` mode.

A ``local`` check runs contained (#5117) and may have two more fields:
``tool_folders``, a list of the full paths of folders that it may read, and
``internet``, true or false.  Without them it has internet and no tool folder.
Whether a folder can be used is judged only when the check runs.

This is a pure module: it performs no file, Git, ``gh``, or network access.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re

from .execution_mode import (
    EXECUTION_MODE_INVALID,
    EXECUTION_MODE_MISSING,
    EXECUTION_MODE_MULTIPLE,
    ExecutionModeError,
    parse_execution_mode,
)
from .trust import TrustConfig

__all__ = [
    'CONFIGURED',
    'NOT_TESTED',
    'PROJECT_CHECKS_INVALID',
    'PROJECT_CHECKS_REFUSAL_CODES',
    'PROJECT_CHECK_COMMAND_INVALID',
    'PROJECT_CHECK_CONFLICTING_TARGET',
    'PROJECT_CHECK_FIELD_MODE_MISMATCH',
    'PROJECT_CHECK_GITHUB_CHECK_INVALID',
    'PROJECT_CHECK_GITHUB_UNTRUSTED',
    'PROJECT_CHECK_INTERNET_INVALID',
    'PROJECT_CHECK_INVALID',
    'PROJECT_CHECK_NAME_DUPLICATE',
    'PROJECT_CHECK_NAME_INVALID',
    'PROJECT_CHECK_NAME_MISSING',
    'PROJECT_CHECK_REQUIRED_ONLY',
    'PROJECT_CHECK_TARGET_MISSING',
    'PROJECT_CHECK_TOOL_FOLDERS_INVALID',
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
PROJECT_CHECK_TOOL_FOLDERS_INVALID = 'PROJECT_CHECK_TOOL_FOLDERS_INVALID'
PROJECT_CHECK_INTERNET_INVALID = 'PROJECT_CHECK_INTERNET_INVALID'

PROJECT_CHECKS_REFUSAL_CODES = frozenset((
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
    PROJECT_CHECK_TOOL_FOLDERS_INVALID,
    PROJECT_CHECK_INTERNET_INVALID,
    EXECUTION_MODE_MISSING,
    EXECUTION_MODE_MULTIPLE,
    EXECUTION_MODE_INVALID,
))
_REFUSAL_CODES = PROJECT_CHECKS_REFUSAL_CODES

_CONTAINMENT_KEYS = frozenset(('tool_folders', 'internet'))
_ALLOWED_ENTRY_KEYS = _CONTAINMENT_KEYS | {
    'name', 'mode', 'command', 'github_check', 'required'}
_CI_TRUST_KEYS = frozenset(('mode', 'github_actions_app_id', 'workflows', 'not_run_checks'))
_WORKFLOW_KEYS = frozenset(
    ('path', 'name', 'runner_names', 'runner_labels', 'code_check', 'docs_check')
)
_WORKFLOW_PATH_RE = re.compile(r'\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml\Z')
_RUNNER_NAME_RE = re.compile(r'[A-Za-z0-9._-]{1,64}\Z')
_GITHUB_ACTIONS_APP_ID = 15368


class ProjectChecksError(ValueError):
    """Refusal raised when a project ``checks`` list is malformed or untrusted.

    Carries a fixed upper-case refusal code and never includes any offending
    caller value in the exception message or attributes.
    """

    def __init__(self, code):
        if type(code) is not str or code not in PROJECT_CHECKS_REFUSAL_CODES:
            code = PROJECT_CHECK_INVALID
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ProjectCheck:
    """Validated project check configuration.

    ``tool_folders`` and ``internet`` have a meaning only for a ``local`` check.
    """

    name: str
    mode: str
    command: tuple[str, ...] | None = None
    github_check: str | None = None
    required: bool = True
    tool_folders: tuple[str, ...] = ()
    internet: bool = True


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


def _is_unique_seq(value, minimum, maximum, predicate):
    return (
        type(value) in (list, tuple)
        and minimum <= len(value) <= maximum
        and all(predicate(item) for item in value)
        and len(set(value)) == len(value)
    )


def _is_valid_runner(value):
    return type(value) is str and _RUNNER_NAME_RE.fullmatch(value) is not None


def _is_valid_hosted_label(value):
    return _is_valid_runner(value) and value != 'self-hosted'


def _is_valid_short_text(value):
    return _is_nonempty_text(value) and len(value) <= 100


def _covered_github_checks(ci_trust):
    if isinstance(ci_trust, TrustConfig):
        ci_trust = ci_trust.ci_trust
    if not isinstance(ci_trust, Mapping) or set(ci_trust.keys()) != _CI_TRUST_KEYS:
        return frozenset()

    ci_mode = ci_trust['mode']
    if type(ci_mode) is not str or ci_mode not in ('github-hosted', 'self-hosted'):
        return frozenset()

    app_id = ci_trust['github_actions_app_id']
    if type(app_id) is not int or app_id != _GITHUB_ACTIONS_APP_ID:
        return frozenset()

    workflows = ci_trust['workflows']
    if type(workflows) not in (list, tuple) or not 1 <= len(workflows) <= 4:
        return frozenset()

    if not _is_unique_seq(ci_trust['not_run_checks'], 0, 8, _is_valid_short_text):
        return frozenset()

    covered = set()

    for workflow in workflows:
        if not isinstance(workflow, Mapping) or set(workflow.keys()) != _WORKFLOW_KEYS:
            return frozenset()

        path = workflow['path']
        if type(path) is not str or _WORKFLOW_PATH_RE.fullmatch(path) is None:
            return frozenset()

        if not _is_valid_short_text(workflow['name']):
            return frozenset()

        runner_names = workflow['runner_names']
        runner_labels = workflow['runner_labels']
        if ci_mode == 'self-hosted':
            if not _is_unique_seq(runner_names, 1, 16, _is_valid_runner):
                return frozenset()
            if runner_labels is not None and not _is_unique_seq(
                runner_labels, 1, 8, _is_valid_runner
            ):
                return frozenset()
        else:
            if runner_names is not None:
                return frozenset()
            valid_flat = _is_unique_seq(runner_labels, 1, 8, _is_valid_hosted_label)
            valid_alts = (
                type(runner_labels) in (list, tuple)
                and 1 <= len(runner_labels) <= 4
                and all(_is_unique_seq(alt, 1, 8, _is_valid_hosted_label) for alt in runner_labels)
            )
            if not (valid_flat or valid_alts):
                return frozenset()

        for field in ('code_check', 'docs_check'):
            check_name = workflow[field]
            if check_name is not None:
                if not _is_valid_short_text(check_name) or check_name in covered:
                    return frozenset()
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
    if type(command) is not list or not command:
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


def _validate_containment(entry):
    """The two settings of a contained ``local`` check, by field name."""
    folders = entry.get('tool_folders', [])
    if type(folders) is not list or not all(
            _is_nonempty_text(folder) and folder.startswith('/') for folder in folders):
        raise ProjectChecksError(PROJECT_CHECK_TOOL_FOLDERS_INVALID)
    internet = entry.get('internet', True)
    if type(internet) is not bool:
        raise ProjectChecksError(PROJECT_CHECK_INTERNET_INVALID)
    return {'tool_folders': tuple(folders), 'internet': internet}


def validate_project_checks(checks, ci_trust=None):
    """Validate a project trust document's ``checks`` list.

    An empty list is valid and returns ``ProjectChecksResult(status=NOT_TESTED,
    checks=())``.  Each non-empty entry is required and must declare a unique
    non-empty ``name``, a valid ``mode`` parsed by ``parse_execution_mode``,
    and exactly one of ``command`` (for ``local``/``remote``) or
    ``github_check`` (for ``github``, covered by ``ci_trust``).  Only a ``local``
    entry may have ``tool_folders`` and ``internet``.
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

        if mode != 'local' and not _CONTAINMENT_KEYS.isdisjoint(entry):
            raise ProjectChecksError(PROJECT_CHECK_FIELD_MODE_MISMATCH)
        if mode in ('local', 'remote'):
            if has_github:
                raise ProjectChecksError(PROJECT_CHECK_FIELD_MODE_MISMATCH)
            command = _validate_command(entry)
            contained = _validate_containment(entry) if mode == 'local' else {}
            validated.append(
                ProjectCheck(name=name, mode=mode, command=command, required=True,
                             **contained)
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
