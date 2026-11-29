"""Project-scoped policy gates from A13.1 sections 4.2 and 4.3.

An allow from these helpers is only an upper bound: it proves nothing about
repository identity, GitHub identity, CI evidence, approval references,
Owner authorization or any other applicable gate. Callers must still pass
every other gate.

All inputs are supplied by the caller. These helpers perform no file, Git or
network access.
"""

from __future__ import annotations

from llmtool import trust

OPERATIONS = frozenset({
    "worktree_write",
    "branch_push",
    "pull_request_write",
    "issue_write",
    "merge",
})


def require_operation_permission(permissions, operation):
    """Refuse unless ``permissions[operation]`` is exactly ``True``.

    The five operation names mirror ``permissions`` in section 4.2. A
    missing permission, a value that is not exactly ``True`` or an unknown
    operation name is refused with ``PROJECT_PERMISSION_DENIED``.

    An allow is only an upper bound. It is not a pass of the repository,
    target-branch, CI, approval or Owner-authorization gates.
    """
    if type(operation) is not str or operation not in OPERATIONS:
        trust._fail("PROJECT_PERMISSION_DENIED")
    if not isinstance(permissions, dict):
        trust._fail("PROJECT_PERMISSION_DENIED")
    if permissions.get(operation) is not True:
        trust._fail("PROJECT_PERMISSION_DENIED")


def require_target_branch(target_branch, requested_target):
    """Refuse unless ``requested_target`` equals ``target_branch`` exactly.

    ``requested_target`` is a pull request base or a merge target. Both
    values must be strings; case folding, whitespace trimming and ref
    normalization are not applied. Any difference is refused with
    ``PROJECT_TARGET_BRANCH_MISMATCH``.

    Passing this check is only an upper bound. It is not a pass of the
    permission, repository, CI, approval or Owner-authorization gates.
    """
    if (
        type(target_branch) is not str
        or type(requested_target) is not str
        or requested_target != target_branch
    ):
        trust._fail("PROJECT_TARGET_BRANCH_MISMATCH")
