"""Validation for binding a Developer branch to a project.

Issue
https://github.com/davidcatcat/davidcattoolsproject/issues/2793:
before a Developer branch is bound to a project, its name and optional
prefix are checked as non-empty strings. ``project_branch_binding``
only inspects the values passed in; it never compares the branch
against a target branch (a later child step performs that comparison)
and it performs no Git, network or filesystem access.
"""

from dataclasses import dataclass
from typing import Optional


class TaskBindingError(Exception):
    """A Developer branch cannot be bound to a project."""

    code = "TASK_BINDING_MISMATCH"


@dataclass(frozen=True)
class DeveloperBranchBinding:
    developer_branch: str
    branch_prefix: Optional[str]


def _is_non_empty_string(value):
    return isinstance(value, str) and value != ""


def project_branch_binding(developer_branch, branch_prefix=None):
    """Validate a Developer branch and its optional binding prefix.

    Returns a ``DeveloperBranchBinding`` record on success. Refuses
    with ``TaskBindingError`` (code ``TASK_BINDING_MISMATCH``) when the
    branch is not a non-empty string, or when a prefix is given that is
    not a non-empty string (a non-string or empty prefix is refused).
    The branch is never compared against a target branch.
    """
    if not _is_non_empty_string(developer_branch):
        raise TaskBindingError(TaskBindingError.code)
    if branch_prefix is not None and not _is_non_empty_string(branch_prefix):
        raise TaskBindingError(TaskBindingError.code)
    return DeveloperBranchBinding(
        developer_branch=developer_branch,
        branch_prefix=branch_prefix,
    )
