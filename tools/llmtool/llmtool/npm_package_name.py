"""Pure format check for an npm package name.

Checks only the shape of a name that an install record or a launcher may
store: a bare name, or a scoped name made of an at sign, a scope, a slash
and a name. This module never does I/O, never queries a registry and
never decides whether a name is free; that is a release decision, not a
format question.
"""

import re

__all__ = ('CODE_MALFORMED', 'CODE_NOT_A_STRING', 'CODE_TOO_LONG',
           'CODE_TOO_SHORT', 'ValidationError', 'validate_package_name')

# A name is 1 to 214 characters long and entirely lowercase. Each part
# (scope and name) starts with a letter or digit, then continues with
# lowercase letters, digits, hyphen, dot or underscore only; neither part
# starts with a dot or underscore, and no other character may appear.
_MAX_LENGTH = 214
_PART = r'[a-z0-9][a-z0-9._-]*'
_SCOPED_RE = re.compile('@(' + _PART + r')/(' + _PART + ')')
_BARE_RE = re.compile(_PART)

CODE_NOT_A_STRING = 'npm_package_name_not_a_string'
CODE_TOO_SHORT = 'npm_package_name_too_short'
CODE_TOO_LONG = 'npm_package_name_too_long'
CODE_MALFORMED = 'npm_package_name_malformed'


class ValidationError(ValueError):
    """Fixed-code error for an invalid package name.

    The message is exactly the fixed code and carries no part of the
    rejected value.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def validate_package_name(value):
    """Validate an npm package name and return ``(scope, name)``.

    A valid name is either a bare name or a scoped name of an at sign,
    a scope, a slash and a name, 1 to 214 characters long, all
    lowercase, with each part starting with a letter or digit and then
    containing only lowercase letters, digits, hyphen, dot or
    underscore. ``scope`` is ``None`` for a bare name, or the scope
    including its at sign for a scoped name; ``name`` is the final part
    in either case. Anything else raises ``ValidationError`` with one
    of the fixed codes, which never includes any part of ``value``.
    No I/O is performed and no registry is consulted.
    """
    if not isinstance(value, str):
        raise ValidationError(CODE_NOT_A_STRING)
    if not value:
        raise ValidationError(CODE_TOO_SHORT)
    if len(value) > _MAX_LENGTH:
        raise ValidationError(CODE_TOO_LONG)
    match = _SCOPED_RE.fullmatch(value)
    if match is not None:
        return '@' + match.group(1), match.group(2)
    if _BARE_RE.fullmatch(value) is not None:
        return None, value
    raise ValidationError(CODE_MALFORMED)
