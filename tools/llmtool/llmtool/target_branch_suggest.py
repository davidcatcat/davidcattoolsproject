"""Suggest the target branch from a parsed GitHub repository object.

Pure function with no I/O. The result is a suggestion only; the setup
wizard still asks the user to confirm the target branch.
"""

import re
from collections.abc import Mapping

from .project_github_identity import _valid_target_branch

# Registration design target branch rule, first half (length and
# charset): 1 to 200 characters, starts with a letter or digit, then
# only letters, digits, dot, underscore, slash and hyphen.
# ``fullmatch`` is used so a trailing newline (which the ``$``
# anchor would accept) is refused. The second half of the rule (the
# ``git check-ref-format`` rules) is decided by the existing
# target-branch validator
# ``project_github_identity._valid_target_branch``; this module keeps
# no local copy of those rules.
_BRANCH_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/-]*')
_MAX_LENGTH = 200

# Fixed refusal code. It never shows the offending value.
INVALID_BRANCH = 'invalid_target_branch'


def suggest_target_branch(repository, branch_mapping):
    """Suggest the target branch from the parsed repository object.

    ``repository`` is the parsed GitHub repository object and
    ``branch_mapping`` is the mapping passed in; both are accepted as
    ``collections.abc.Mapping`` instances. The suggestion is read from
    ``repository['default_branch']``; ``branch_mapping`` is not the
    source of the value. The value must satisfy both halves of the
    registration design target branch rule to be returned. The first
    half (length and charset) keeps it to a string of 1 to 200
    characters that starts with a letter or digit, then contains only
    letters, digits, dot, underscore, slash and hyphen. The second half
    (the ``git check-ref-format --branch`` rules) is decided by the
    existing target-branch validator
    ``project_github_identity._valid_target_branch``. When both halves
    pass, the value is returned. Otherwise the fixed refusal code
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
    # First half: length and charset.
    if len(value) > _MAX_LENGTH or _BRANCH_RE.fullmatch(value) is None:
        return INVALID_BRANCH
    # Second half: the git check-ref-format rules, owned by the
    # existing target-branch validator.
    if not _valid_target_branch(value):
        return INVALID_BRANCH
    return value
