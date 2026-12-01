"""Suggest the target branch from a parsed GitHub repository object.

Pure function with no I/O. The result is a suggestion only; the setup
wizard still asks the user to confirm the target branch.
"""

import re
from collections.abc import Mapping

# Registration design target branch rule: 1 to 200 characters, starts with
# a letter or digit, then only letters, digits, dot, underscore, slash and
# hyphen. ``fullmatch`` is used so a trailing newline (which the ``$``
# anchor would accept) is refused.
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
    source of the value. When that value is a string of 1 to 200
    characters that starts with a letter or digit, then contains only
    letters, digits, dot, underscore, slash and hyphen; contains no two
    consecutive dots; and does not end with a slash, end with ``.lock``,
    start with a dot or end with a dot (the registration design target
    branch rule), the value is returned. Otherwise the fixed refusal code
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
    if _BRANCH_RE.fullmatch(value) is None:
        return INVALID_BRANCH
    if len(value) > _MAX_LENGTH:
        return INVALID_BRANCH
    if '..' in value:
        return INVALID_BRANCH
    if value.endswith('/') or value.endswith('.'):
        return INVALID_BRANCH
    if value.endswith('.lock'):
        return INVALID_BRANCH
    return value
