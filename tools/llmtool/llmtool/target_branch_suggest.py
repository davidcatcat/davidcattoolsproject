"""Suggest the target branch from a parsed GitHub repository object.

Pure function with no I/O. The result is a suggestion only; the setup
wizard still asks the user to confirm the target branch.
"""

from collections.abc import Mapping

from .project_github_identity import valid_registration_target_branch

# Fixed refusal code. It never shows the offending value.
INVALID_BRANCH = 'invalid_target_branch'


def suggest_target_branch(repository, branch_mapping):
    """Suggest the target branch from the parsed repository object.

    ``repository`` is the parsed GitHub repository object and
    ``branch_mapping`` is the mapping passed in; both are accepted as
    ``collections.abc.Mapping`` instances. The suggestion is read from
    ``repository['default_branch']``; ``branch_mapping`` is not the
    source of the value. The value must satisfy the full registration
    design target branch rule, which is decided by the public function
    ``project_github_identity.valid_registration_target_branch``: it
    must be a string of 1 to 200 characters that starts with a letter
    or digit, then contains only letters, digits, dot, underscore,
    slash and hyphen, and it must also pass the ``git
    check-ref-format`` half of the rule. When the rule passes, the
    value is returned. Otherwise the fixed refusal code
    ``INVALID_BRANCH`` is returned; it never shows a value.
    """
    if not isinstance(repository, Mapping):
        return INVALID_BRANCH
    if not isinstance(branch_mapping, Mapping):
        return INVALID_BRANCH
    if 'default_branch' not in repository:
        return INVALID_BRANCH
    value = repository['default_branch']
    if not isinstance(value, str):
        return INVALID_BRANCH
    # The full registration design rule (length and charset plus the
    # git check-ref-format rules), owned by the existing module.
    if not valid_registration_target_branch(value):
        return INVALID_BRANCH
    return value
