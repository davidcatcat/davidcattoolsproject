"""Pure fail-closed target-branch guards for review observation, registration, and authorship.

Performs no file, Git, gh, or network access and never includes offending
branch values in refusal messages.
"""
import re

from .task_review import reject

_CONTROL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')
_FORBIDDEN_REF_SUBSTRINGS = ('..', '//', '@{', '\\', '~', '^', ':', '?', '*', '[')


def validate_target_branch(target_branch: str) -> str:
    """Validate an explicit Git target branch name without a refs/heads/ prefix.

    Refuses missing, non-string, prefixed, or malformed branch names fail-closed
    with PROJECT_TARGET_BRANCH_INVALID without echoing the offending value.
    """
    if type(target_branch) is not str or not target_branch:
        reject('PROJECT_TARGET_BRANCH_INVALID')
    if (
        target_branch != target_branch.strip()
        or any(ch.isspace() for ch in target_branch)
        or _CONTROL_CHAR_RE.search(target_branch) is not None
    ):
        reject('PROJECT_TARGET_BRANCH_INVALID')
    if target_branch.startswith('refs/heads/'):
        reject('PROJECT_TARGET_BRANCH_INVALID')
    if (
        target_branch == '@'
        or target_branch.startswith(('-', '/', '.'))
        or target_branch.endswith(('/', '.', '.lock'))
        or any(token in target_branch for token in _FORBIDDEN_REF_SUBSTRINGS)
    ):
        reject('PROJECT_TARGET_BRANCH_INVALID')
    if any(part.startswith('.') or part.endswith('.lock') for part in target_branch.split('/')):
        reject('PROJECT_TARGET_BRANCH_INVALID')
    return target_branch


def _reject_target_branch_match(value: str, target_branch: str, refusal_code: str) -> str:
    validated_target = validate_target_branch(target_branch)
    if type(value) is not str or not value or value == validated_target:
        reject(refusal_code)
    return value


def check_review_observation_branch(branch: str, target_branch: str) -> str:
    """Refuse a review observation branch that is empty or equals target_branch."""
    return _reject_target_branch_match(branch, target_branch, 'REVIEW_BRANCH_INVALID')


def check_registered_agent_branch_prefix(branch_prefix: str, target_branch: str) -> str:
    """Refuse a registered agent branch_prefix that is empty or equals target_branch."""
    return _reject_target_branch_match(branch_prefix, target_branch, 'REVIEW_REGISTRATION_INVALID')


def check_host_authorship_branch(branch: str, target_branch: str) -> str:
    """Refuse a host-authorship branch that is empty or equals target_branch."""
    return _reject_target_branch_match(branch, target_branch, 'REVIEW_IDENTITY_NOT_ATTESTED')
