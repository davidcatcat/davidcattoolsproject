"""Validation for Developer task branch bindings against a project target branch.

A Developer binding must never use the project target branch itself, with
or without a prefix (proposed in
``docs/design/a13-1-github-target-identity-design.md`` section 1 item 2,
issue #2793). A collision, or a branch or prefix that is not a non-empty
string, is refused with the design-named code ``TASK_BINDING_MISMATCH``.
An invalid project target branch is refused with
``PROJECT_TARGET_BRANCH_INVALID`` through the existing validation in the
``project_github_identity`` module. Comparisons are exact and
case-sensitive, as Git refs are, so names that only start or end with the
target name are allowed. A refusal carries only the code, never the
offending value. This module performs no Git, GitHub, network or
filesystem access.
"""

from .project_github_identity import (
    ProjectTargetBranchError,
    _valid_target_branch,
)


class TaskBranchBindingError(Exception):
    """A task branch binding conflicts with the project target branch."""

    code = "TASK_BINDING_MISMATCH"


def _is_non_empty_string(value):
    return isinstance(value, str) and value != ""


def validate_task_branch_binding(branch, branch_prefix, target_branch):
    """Refuse a task branch binding that collides with the target branch.

    ``branch`` must be a non-empty string and ``branch_prefix``, when it is
    not ``None``, must also be a non-empty string; either must not equal the
    project target branch. The target branch is checked first through the
    existing ``project_github_identity`` validation and is refused with
    ``ProjectTargetBranchError`` when invalid; every other refusal is a
    ``TaskBranchBindingError``. Comparisons are exact and case-sensitive.
    Returns ``None`` when the binding is accepted.
    """
    if not _valid_target_branch(target_branch):
        raise ProjectTargetBranchError(ProjectTargetBranchError.code)
    if not _is_non_empty_string(branch):
        raise TaskBranchBindingError(TaskBranchBindingError.code)
    if branch_prefix is not None and not _is_non_empty_string(branch_prefix):
        raise TaskBranchBindingError(TaskBranchBindingError.code)
    if branch == target_branch:
        raise TaskBranchBindingError(TaskBranchBindingError.code)
    if branch_prefix is not None and branch_prefix == target_branch:
        raise TaskBranchBindingError(TaskBranchBindingError.code)
    return None
