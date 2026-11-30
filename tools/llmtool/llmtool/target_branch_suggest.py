"""Suggest the target branch from a parsed GitHub repository object.

Pure function with no I/O. The result is a suggestion only; the setup
wizard still asks the user to confirm the target branch.
"""

import re

# Registration design target branch rule: 1 to 200 characters, starts with
# a letter or digit, then only letters, digits, dot, underscore, slash and
# hyphen.
_BRANCH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]*$')
_MAX_LENGTH = 200

# Fixed refusal code. It never shows the offending value.
INVALID_BRANCH = 'invalid_target_branch'


def suggest_target_branch(repository, branch_mapping):
    """Yield the suggested target branch for ``repository``.

    ``repository`` is the parsed GitHub repository object (a mapping) and
    ``branch_mapping`` is the mapping passed in. When
    ``branch_mapping['default_branch']`` is a string of 1 to 200 characters
    that starts with a letter or digit, then contains only letters,
    digits, dot, underscore, slash and hyphen; contains no two consecutive
    dots; and does not end with a slash, end with ``.lock``, start with a
    dot or end with a dot (the registration design target branch rule),
    that value is returned. Otherwise the fixed refusal code
    ``INVALID_BRANCH`` is returned; it never shows a value.
    """
    if not isinstance(repository, dict):
        return INVALID_BRANCH
    if not isinstance(branch_mapping, dict):
        return INVALID_BRANCH
    if 'default_branch' not in branch_mapping:
        return INVALID_BRANCH
    value = branch_mapping['default_branch']
    if not isinstance(value, str):
        return INVALID_BRANCH
    if not _BRANCH_RE.match(value):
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
