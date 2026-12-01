"""Validation for project-scoped GitHub identity and target branch settings.

The record is proposed in ``docs/design/a13-1-github-target-identity-design.md``
section 1 item 1 and section 2 item 1. Validation only inspects the values
passed in; it performs no Git, GitHub, network or filesystem access.
"""

from dataclasses import dataclass
from pathlib import Path

from .github_identity import _GITHUB_LOGIN_PATTERN, GitHubIdentityError


class ProjectTargetBranchError(Exception):
    """A configured project target branch is invalid."""

    code = "PROJECT_TARGET_BRANCH_INVALID"


@dataclass(frozen=True)
class ProjectGitHubIdentity:
    owner_login: str
    ai_login: str
    ai_gh_config_dir: str
    target_branch: str


_REF_PREFIX = "refs/heads/"
_INVALID_REF_CHARS = frozenset(" ~^:?*[\\")


def _valid_login(login):
    return (isinstance(login, str)
            and _GITHUB_LOGIN_PATTERN.fullmatch(login) is not None)


def _valid_ai_gh_config_dir(value):
    if not isinstance(value, str) or not value:
        return False
    return Path(value).is_absolute()


def _valid_target_branch(target_branch):
    """Apply the documented ``git check-ref-format`` rules to a branch name."""
    if not isinstance(target_branch, str) or not target_branch:
        return False
    if target_branch.startswith("-"):
        return False
    if target_branch.startswith(_REF_PREFIX) or target_branch == "@":
        return False
    ref = _REF_PREFIX + target_branch
    if ref.endswith("/") or ref.endswith(".") or "//" in ref:
        return False
    if ".." in ref or "@{" in ref:
        return False
    for character in ref:
        if character in _INVALID_REF_CHARS:
            return False
        if ord(character) < 0x20 or ord(character) == 0x7F:
            return False
    for component in ref.split("/"):
        if component.startswith(".") or component.endswith(".lock"):
            return False
    return True


_REGISTRATION_BRANCH_MAX_LENGTH = 200
_REGISTRATION_LEADING_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789")
_REGISTRATION_BODY_CHARS = (
    _REGISTRATION_LEADING_CHARS | frozenset("._/-"))


def valid_registration_target_branch(target_branch):
    """Apply the full registration input target branch rule.

    A value passes only if it is a string of 1 to 200 characters that
    starts with a letter or digit, then contains only letters, digits,
    dot, underscore, slash and hyphen, and also passes the existing
    target branch validator ``_valid_target_branch`` (the ``git
    check-ref-format`` half of the rule). The charset half also
    refuses a trailing newline.
    """
    if not isinstance(target_branch, str) or not target_branch:
        return False
    if len(target_branch) > _REGISTRATION_BRANCH_MAX_LENGTH:
        return False
    if target_branch[0] not in _REGISTRATION_LEADING_CHARS:
        return False
    for character in target_branch[1:]:
        if character not in _REGISTRATION_BODY_CHARS:
            return False
    return _valid_target_branch(target_branch)


def project_github_identity(owner_login, ai_login, ai_gh_config_dir,
                            target_branch, task_branch_prefix,
                            reviewer_branch_prefix):
    """Validate and return one project-scoped GitHub identity record."""
    if (not _valid_login(owner_login)
            or not _valid_login(ai_login)
            or owner_login == ai_login
            or not _valid_ai_gh_config_dir(ai_gh_config_dir)):
        raise GitHubIdentityError(GitHubIdentityError.code)
    if (not valid_registration_target_branch(target_branch)
            or target_branch == task_branch_prefix
            or target_branch == reviewer_branch_prefix):
        raise ProjectTargetBranchError(ProjectTargetBranchError.code)
    return ProjectGitHubIdentity(
        owner_login=owner_login,
        ai_login=ai_login,
        ai_gh_config_dir=ai_gh_config_dir,
        target_branch=target_branch,
    )
