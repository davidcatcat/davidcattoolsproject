"""Validation of a Developer branch before it is bound to a project.

The branch name and its optional prefix are each checked as non-empty
strings before any target-branch comparison is made; that comparison
belongs to a later child. Validation only inspects the values passed
in; it performs no Git, network or filesystem access.
"""

from dataclasses import dataclass
from typing import Optional


class TaskBindingMismatchError(Exception):
    """A Developer branch or its optional prefix cannot be bound."""

    code = "TASK_BINDING_MISMATCH"


@dataclass(frozen=True)
class DeveloperBranchBinding:
    developer_branch: str
    branch_prefix: Optional[str] = None


def _valid_name(value):
    """A required value must be a non-empty string."""
    return isinstance(value, str) and value != ""


def _valid_optional_prefix(value):
    """An omitted prefix is allowed; a supplied one must be a non-empty
    string."""
    return value is None or _valid_name(value)


def project_branch_binding(developer_branch, branch_prefix=None):
    """Validate a Developer branch name and its optional prefix.

    Raises ``TaskBindingMismatchError`` with code ``TASK_BINDING_MISMATCH``
    when ``developer_branch`` is not a non-empty string, or when a
    supplied ``branch_prefix`` is not a non-empty string. The branch is
    not compared against any target branch.
    """
    if (not _valid_name(developer_branch)
            or not _valid_optional_prefix(branch_prefix)):
        raise TaskBindingMismatchError(TaskBindingMismatchError.code)
    return DeveloperBranchBinding(
        developer_branch=developer_branch,
        branch_prefix=branch_prefix,
    )