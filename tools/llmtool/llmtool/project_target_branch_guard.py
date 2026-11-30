"""Fail-closed guard for project target branches.

Design note ``docs/design/a13-1-github-target-identity-design.md`` section 1
item 3 requires callers outside the audited consumer set to refuse a project
whose target branch is not ``main``. This module only inspects the values
passed in; it performs no filesystem, process, repository or network access.
"""

from .project_github_identity import (
    ProjectTargetBranchError,
    _valid_target_branch,
)


class ProjectTargetBranchUnsupportedError(Exception):
    """A caller that is not audited cannot support the target branch."""

    code = "PROJECT_TARGET_BRANCH_UNSUPPORTED"


def require_supported_target_branch(target_branch, caller_audited):
    """Return the unchanged branch or refuse fail-closed.

    ``caller_audited`` must be an exact bool. An audited caller may use any
    valid target branch. An unaudited caller may only use ``main`` and must
    otherwise refuse; the branch is never rewritten or defaulted.
    """
    if type(caller_audited) is not bool:
        raise ProjectTargetBranchUnsupportedError(
            ProjectTargetBranchUnsupportedError.code
        )
    if not _valid_target_branch(target_branch):
        raise ProjectTargetBranchError(ProjectTargetBranchError.code)
    if not caller_audited and target_branch != "main":
        raise ProjectTargetBranchUnsupportedError(
            ProjectTargetBranchUnsupportedError.code
        )
    return target_branch
