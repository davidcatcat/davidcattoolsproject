"""Pure fail-closed target-branch guards for review observation, registration, and authorship.

Performs no file, Git, gh, or network access and never includes offending
branch values in refusal messages.
"""
from .project_github_identity import _valid_target_branch
from .task_review import reject


def validate_target_branch(target_branch: str) -> str:
    """Validate an explicit Git target branch name without a refs/heads/ prefix.

    Delegates to ``project_github_identity._valid_target_branch`` so target
    branch validation uses one package rule set, and refuses missing,
    non-string, prefixed, or malformed branch names fail-closed with
    PROJECT_TARGET_BRANCH_INVALID without echoing the offending value.
    """
    if not _valid_target_branch(target_branch):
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
