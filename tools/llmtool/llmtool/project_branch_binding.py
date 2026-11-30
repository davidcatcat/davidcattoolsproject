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


# Sentinel so an omitted prefix is told apart from an explicit ``None``.
_NO_PREFIX = object()


def _valid_name(value):
    """A value must be a non-empty string."""
    return isinstance(value, str) and value != ""


def project_branch_binding(developer_branch, branch_prefix=_NO_PREFIX):
    """Validate a Developer branch name and its optional prefix.

    Raises ``TaskBindingMismatchError`` with code ``TASK_BINDING_MISMATCH``
    when ``developer_branch`` is not a non-empty string, or when a
    supplied ``branch_prefix`` is not a non-empty string (an explicit
    ``None`` or the empty string is refused). The branch is not compared
    against any target branch.
    """
    if not _valid_name(developer_branch):
        raise TaskBindingMismatchError(TaskBindingMismatchError.code)
    if branch_prefix is not _NO_PREFIX and not _valid_name(branch_prefix):
        raise TaskBindingMismatchError(TaskBindingMismatchError.code)
    return DeveloperBranchBinding(
        developer_branch=developer_branch,
        branch_prefix=None if branch_prefix is _NO_PREFIX else branch_prefix,
    )